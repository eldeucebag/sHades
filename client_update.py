#!/usr/bin/env python3
"""P11 arrow 5: the CLIENT updater. The one file that talks HTTPS on the
client, and only toward the release host for its own APK.

GitHub hosts the APK and its checksum. Android's DownloadManager stages
the APK, and the installer receives a read grant for the verified content
URI. Guild communication uses the separate Reticulum protocol.
"""
import hashlib
import os
import time
import re
import urllib.request

APP_APK_RE = re.compile(r"^shades-([0-9.]+)-arm64-v8a-debug\.apk$")
UA = "sHades-client-updater"
HTTP_TIMEOUT = 20

# the release repo this APK came from (the client updates along it)
REPO = "eldeucebag/sHades"
LATEST_PATTERN = "https://api.github.com/repos/%s/releases/latest" % REPO


class HttpError(Exception):
    def __init__(self, msg):
        super(HttpError, self).__init__(msg)


def parse_version(text):
    """Mirror of the server core's compare: dotted ints, 'v' tolerated."""
    if not text:
        return None
    t = str(text).strip()
    if t[:1] in ("v", "V"):
        t = t[1:]
    parts = t.split(".")
    if not parts or any(p == "" or not p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def update_decision(my_version, server_version, channel):
    """Pure: None = nothing to do; (version) = offer server_version."""
    if (channel or "").strip().lower() != "github":
        return None
    mine, theirs = parse_version(my_version), parse_version(server_version)
    if mine is None or theirs is None or mine >= theirs:
        return None
    return theirs


def newest_client_asset(assets, since=None):
    """Pick the newest arm64 APK asset (optionally strictly-newer than
    `since`); its .sha256 companion must exist. Returns
    {version, apk_url, apk_name, sha_url} or None."""
    best = None
    for a in (assets or []):
        name = (a.get("name") or "")
        m = APP_APK_RE.match(name)
        if not m:
            continue
        v = parse_version(m.group(1))
        if v is None:
            continue
        if since is not None:
            base = parse_version(since)
            if base is None:
                raise HttpError("current version carries no parseable literal")
            if v <= base:
                continue
        if best is not None and v <= best[0]:
            continue
        best = (v, a.copy())
    if best is None:
        return None
    apk = best[1]
    sha = None
    for a in (assets or []):
        if a.get("name") == apk.get("name") + ".sha256":
            sha = a
            break
    if sha is None:
        return None
    return {"version": ".".join(str(x) for x in best[0]),
            "apk_name": apk.get("name"),
            "apk_url": apk.get("browser_download_url"),
            "sha_url": sha.get("browser_download_url")}


def fetch(url, timeout=HTTP_TIMEOUT):
    """The one https/https-any-scheme GET the client is allowed."""
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except Exception as e:  # urllib raises too many shapes to count
        raise HttpError("fetch failed: %s" % e)


def parse_sha_file(body):
    first = (body or b"").decode("ascii", "replace").split("\n")[0].strip()
    parts = first.split()
    if len(parts) == 1 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
        return parts[0]
    if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
        return parts[0]
    raise HttpError("sha companion body carries no digest")


def _check_sha(digest, expected):
    if digest.lower() != (expected or "").lower():
        raise HttpError("downloaded APK checksum does not match the release")


def _android_activity(autoclass):
    return autoclass("org.kivy.android.PythonActivity").mActivity


def download_with_dm(apk_url, apk_name, sha_hex, dm=None, sha_bytes=None):
    """Return a verified content URI, or verify bytes passed by a test caller."""
    if sha_bytes is not None:
        _check_sha(hashlib.sha256(sha_bytes).hexdigest(), sha_hex)
        return sha_bytes

    download_id = None
    try:
        from jnius import autoclass, cast

        Uri = autoclass("android.net.Uri")
        Manager = autoclass("android.app.DownloadManager")
        Request = autoclass("android.app.DownloadManager$Request")
        Query = autoclass("android.app.DownloadManager$Query")
        if dm is None:
            Context = autoclass("android.content.Context")
            service = _android_activity(autoclass).getSystemService(Context.DOWNLOAD_SERVICE)
            dm = cast("android.app.DownloadManager", service)
        request = Request(Uri.parse(apk_url))
        request.setTitle(apk_name)
        request.setMimeType("application/vnd.android.package-archive")
        download_id = dm.enqueue(request)
        query = Query().setFilterById([download_id])
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            cursor = dm.query(query)
            try:
                status = (cursor.getInt(cursor.getColumnIndexOrThrow(Manager.COLUMN_STATUS))
                          if cursor.moveToFirst() else None)
                if status == Manager.STATUS_FAILED:
                    reason = cursor.getInt(cursor.getColumnIndexOrThrow(Manager.COLUMN_REASON))
                    raise HttpError("Android APK download failed (reason %s)" % reason)
            finally:
                cursor.close()
            if status == Manager.STATUS_SUCCESSFUL:
                break
            time.sleep(1)
        else:
            raise HttpError("Android APK download timed out")

        descriptor = dm.openDownloadedFile(download_id)
        try:
            fd = descriptor.detachFd()
        finally:
            descriptor.close()
        with os.fdopen(fd, "rb") as stream:
            # hashlib.file_digest is py3.11+; the build workflow's lint+import
            # job runs an older python (and p4a's device python may too), so
            # digest in chunks instead.
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(65536), b""):
                digest.update(chunk)
            _check_sha(digest.hexdigest(), sha_hex)
        uri = dm.getUriForDownloadedFile(download_id)
        if uri is None or uri.getScheme() != "content":
            raise HttpError("Android did not return a readable APK URI")
        return uri
    except Exception as exc:
        if download_id is not None:
            try:
                dm.remove([download_id])
            except Exception:
                pass
        if isinstance(exc, HttpError):
            raise
        raise HttpError("download failed: %s" % exc) from exc


def install_intent(apk_uri, apk_name, installer=None, activity=None):
    """Open the package installer with temporary access to the verified APK."""
    mime = "application/vnd.android.package-archive"
    if installer is not None:
        return installer(apk_uri, mime)
    try:
        from jnius import autoclass
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        act = activity if activity is not None else _android_activity(autoclass)
        if not act.getPackageManager().canRequestPackageInstalls():
            Settings = autoclass("android.provider.Settings")
            intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES)
            intent.setData(Uri.parse("package:" + act.getPackageName()))
            act.startActivity(intent)
            return False
        intent = Intent(Intent.ACTION_VIEW)
        intent.setDataAndType(apk_uri, mime)
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        act.startActivity(intent)
        return True
    except Exception as exc:
        raise HttpError("installer handoff failed: %s" % exc) from exc


def save_candidate(bytes_, apk_name, dest_dir, writer=None):
    """Park the verified apk for the installer; the lane seams `writer`."""
    if writer is not None:
        return writer(bytes_, apk_name, dest_dir)
    import os
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, apk_name)
    with open(path, "wb") as f:
        f.write(bytes_)
    return path
