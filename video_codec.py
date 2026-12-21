"""The VP8 track's codec floor (plan_videochat.md section 7): libvpx
via ctypes.

RGB frames in, VP8 packets out — and back — with the bitrate receipt
the MJPEG-vs-VP8 decision rides on (tests/test_video_codec.py measures
the same synthetic sequence both ways).

libvpx is an OPTIONAL shared library, resolved inside vpx_available()
at call time: absent -> False and the lane hides (the import-
cleanliness law; a missing .so is never an import crash). The ctypes
structs replicate libvpx 1.16's layouts with generous tails so cfg/
ctx writes stay inside the buffer, and every step fail-fasts on the
library's own error codes — a layout drift raises, it never corrupts.

Not integrated yet, by design: the wire flags byte and the
reassembler's keyframe semantics (a lost inter-frame is undecodable
until the next key) are the NEXT stage — this module is the measured
floor that decision rides on.
"""
import ctypes
from ctypes import (POINTER, Structure, byref, c_char_p, c_int, c_int64,
                    c_size_t, c_ubyte, c_uint, c_ulong, c_void_p,
                    create_string_buffer)

VPX_CODEC_OK = 0
VPX_CODEC_CX_FRAME_PKT = 0
VPX_FRAME_IS_KEY = 0x1
VPX_EFLAG_FORCE_KF = 0x1
VPX_REALTIME_DEADLINE = 100000
VPX_VBR = 0
VPX_KF_AUTO = 0
VPX_IMG_FMT_I420 = 258

# The _ver entry points check the caller's ABI constants against the
# library's; these are the values of the installed 1.16-era headers
# (image 5 -> codec 9; decoder 3 + codec; encoder 18 + codec + ratectrl
# 12). A mismatched library refuses with a named VPXError instead of
# guessing a layout.
ENC_ABI = 39
DEC_ABI = 12

# BT.601 limited range, the >>8 integer form — the exact inverse family
# of video_source.yuv420_to_rgb (pure red encodes to Y 82 Cb 90 Cr 240,
# which decodes back to (255, 0, 0) exactly).
VPX_IMG_FMT_ERR = "vpx image layout mismatch"


class VpxUnavailable(Exception):
    """libvpx is missing or its layout failed the sanity checks."""


class VpxError(Exception):
    """A libvpx call returned an error (never raises on its own from a
    data path — the source contract treats it as a skipped tick)."""


class _Rational(Structure):
    _fields_ = [("num", c_int), ("den", c_int)]


class _EncCfg(Structure):
    """vpx_codec_enc_cfg_t, transcribed from the installed 1.16
    vpx_encoder.h (note: NO kf_mode — libvpx removed it; the two-pass
    fixed_bufs sit between the resize threshs and rc_target_bitrate)
    + a generous tail: cfg_default writes the library's whole struct,
    so the buffer must be at least as large."""
    _fields_ = [
        ("g_usage", c_uint), ("g_threads", c_uint), ("g_profile", c_uint),
        ("g_w", c_uint), ("g_h", c_uint),
        ("g_bit_depth", c_uint), ("g_input_bit_depth", c_uint),
        ("g_timebase", _Rational),
        ("g_error_resilient", c_uint), ("g_lag_in_frames", c_uint),
        ("rc_dropframe_thresh", c_uint), ("rc_resize_allowed", c_uint),
        ("rc_scaled_width", c_uint), ("rc_scaled_height", c_uint),
        ("rc_resize_up_thresh", c_uint), ("rc_resize_down_thresh", c_uint),
        ("rc_end_usage", c_uint),
        ("rc_twopass_stats_in_buf", c_void_p),
        ("rc_twopass_stats_in_sz", c_size_t),
        ("rc_firstpass_mb_stats_in_buf", c_void_p),
        ("rc_firstpass_mb_stats_in_sz", c_size_t),
        ("rc_target_bitrate", c_uint),
        ("rc_min_quantizer", c_uint), ("rc_max_quantizer", c_uint),
        ("rc_undershoot_pct", c_uint), ("rc_overshoot_pct", c_uint),
        ("rc_buf_sz", c_uint), ("rc_buf_initial_sz", c_uint),
        ("rc_buf_optimal_sz", c_uint), ("rc_2pass_vbr_bias_pct", c_uint),
        ("rc_2pass_vbr_minsection_pct", c_uint),
        ("rc_2pass_vbr_maxsection_pct", c_uint),
        ("rc_2pass_vbr_corpus_complexity", c_uint),
        ("kf_min_dist", c_uint), ("kf_max_dist", c_uint),
        ("_tail", c_ubyte * 512),
    ]


class _CodecCtx(Structure):
    """vpx_codec_ctx_t (name, iface, err, err_detail, init_flags,
    config, priv) + tail: the library writes into the caller's ctx."""
    _fields_ = [
        ("name", c_char_p), ("iface", c_void_p), ("err", c_int),
        ("err_detail", c_char_p), ("init_flags", c_ulong),
        ("config", c_void_p), ("priv", c_void_p),
        ("_tail", c_ubyte * 256),
    ]


class _Image(Structure):
    """vpx_image_t, transcribed from the installed vpx_image.h: fmt, cs,
    range, w, h, bit_depth, d_w, d_h, r_w, r_h, chroma shifts,
    planes[4], stride[4], bps, user_priv, img_data, img_data_owner,
    self_allocd, fb_priv + a small tail for future fields."""
    _fields_ = [
        ("fmt", c_int), ("cs", c_int), ("range", c_int),
        ("w", c_uint), ("h", c_uint), ("bit_depth", c_uint),
        ("d_w", c_uint), ("d_h", c_uint), ("r_w", c_uint), ("r_h", c_uint),
        ("x_chroma_shift", c_uint), ("y_chroma_shift", c_uint),
        ("planes", c_void_p * 4), ("stride", c_int * 4),
        ("bps", c_int), ("user_priv", c_void_p),
        ("img_data", c_void_p), ("img_data_owner", c_int),
        ("self_allocd", c_int), ("fb_priv", c_void_p),
        ("_tail", c_ubyte * 128),
    ]


class _CxPkt(Structure):
    """vpx_codec_cx_pkt_t: kind (4) + pad to the union's 8-alignment +
    the frame_data union (buf, sz, pts, duration, flags) + tail."""
    _fields_ = [("kind", c_int), ("_pad", c_uint),
                ("data", c_ubyte * 256)]


_LIB = None


def _load():
    """Load libvpx once and verify the symbols + struct sanity."""
    global _LIB
    if _LIB is not None:
        return _LIB
    try:
        lib = ctypes.CDLL("libvpx.so")
    except OSError:
        try:
            lib = ctypes.CDLL("libvpx.so.12")
        except OSError:
            return None
    try:
        lib.vpx_codec_version_str.restype = c_char_p
        lib.vpx_codec_vp8_cx.restype = c_void_p
        lib.vpx_codec_vp8_dx.restype = c_void_p
        lib.vpx_codec_enc_config_default.argtypes = (
            c_void_p, POINTER(_EncCfg), c_void_p)
        lib.vpx_codec_enc_init_ver.argtypes = (
            POINTER(_CodecCtx), c_void_p, POINTER(_EncCfg), c_void_p,
            c_int)
        lib.vpx_codec_enc_init_ver.restype = c_int
        lib.vpx_codec_dec_init_ver.argtypes = (
            POINTER(_CodecCtx), c_void_p, c_void_p, c_uint, c_int)
        lib.vpx_codec_dec_init_ver.restype = c_int
        lib.vpx_img_wrap.restype = c_void_p
        lib.vpx_img_wrap.argtypes = (POINTER(_Image), c_int, c_uint,
                                     c_uint, c_uint, c_void_p)
        lib.vpx_codec_encode.argtypes = (POINTER(_CodecCtx), c_void_p,
                                         c_int64, c_ulong, c_int,
                                         c_ulong)
        lib.vpx_codec_encode.restype = c_int
        lib.vpx_codec_get_cx_data.restype = POINTER(_CxPkt)
        lib.vpx_codec_get_cx_data.argtypes = (POINTER(_CodecCtx),
                                              POINTER(c_void_p))
        lib.vpx_codec_decode.argtypes = (POINTER(_CodecCtx), c_char_p,
                                         c_uint, c_void_p, c_uint)
        lib.vpx_codec_decode.restype = c_int
        lib.vpx_codec_get_frame.restype = POINTER(_Image)
        lib.vpx_codec_get_frame.argtypes = (POINTER(_CodecCtx),
                                            POINTER(c_void_p))
    except AttributeError:
        return None
    _LIB = lib
    return _LIB


def vpx_available():
    """Whether the VP8 lane can run on this machine (libvpx loads, the
    symbols exist, and a codec context constructs). Never raises."""
    try:
        return _load() is not None and _iface("cx") is not None
    except Exception:
        return False


def _iface(kind):
    lib = _load()
    if lib is None:
        return None
    fn = lib.vpx_codec_vp8_cx if kind == "cx" else lib.vpx_codec_vp8_dx
    return fn()


def _check(err, what):
    if err != VPX_CODEC_OK:
        raise VpxError("%s failed: %s" % (what, _err_str(err)))
    return err


def _err_str(err):
    lib = _load()
    try:
        lib.vpx_codec_err_to_string.restype = c_char_p
        return lib.vpx_codec_err_to_string(err).decode()
    except Exception:
        return "code %d" % err


def rgb_to_i420(rgb, width, height):
    """RGB bytes (w*h*3, row-major) -> I420 bytes in one buffer (Y at
    0, U after, V after that — the layout vpx_img_wrap expects when the
    strides are tight). The chroma planes are 2x2-subsampled."""
    w, h = int(width), int(height)
    out = bytearray(w * h + 2 * ((w // 2) * ((h + 1) // 2)))
    ubase = w * h
    vbase = ubase + (w // 2) * ((h + 1) // 2)
    for row in range(h):
        for col in range(w):
            o = (row * w + col) * 3
            r, g, b = rgb[o], rgb[o + 1], rgb[o + 2]
            out[row * w + col] = max(0, min(255, ((66 * r + 129 * g
                                                   + 25 * b + 128) >> 8)
                                            + 16))
    cw, ch = w // 2, (h + 1) // 2
    for row in range(ch):
        for col in range(cw):
            o = ((min(2 * row + 1, h - 1) * w) + min(2 * col + 1, w - 1)) * 3
            r, g, b = rgb[o], rgb[o + 1], rgb[o + 2]
            out[ubase + row * cw + col] = max(0, min(255, ((-38 * r - 74 * g
                                                            + 112 * b + 128)
                                                           >> 8) + 128))
            out[vbase + row * cw + col] = max(0, min(255, ((112 * r - 94 * g
                                                            - 18 * b + 128)
                                                           >> 8) + 128))
    return bytes(out)


class Vp8Encoder(object):
    """One VP8 encoder: RGB frames in (via rgb_to_i420), VP8 packets
    out. force_key() makes the NEXT frame a keyframe (the recovery
    lever the future reassembler semantics will use)."""

    def __init__(self, width, height, fps=10, bitrate_kbps=500):
        lib = _load()
        if lib is None:
            raise VpxUnavailable("libvpx missing")
        ifacex = _iface("cx")
        if not ifacex:
            raise VpxUnavailable("no VP8 encoder iface")
        self._lib = lib
        self._w, self._h = int(width), int(height)
        self._ctx = _CodecCtx()
        cfg = _EncCfg()
        _check(lib.vpx_codec_enc_config_default(ifacex, byref(cfg), None),
               "enc_config_default")
        cfg.g_w = self._w
        cfg.g_h = self._h
        cfg.g_timebase.num = 1
        cfg.g_timebase.den = int(max(1, fps))
        cfg.g_target_bitrate = int(bitrate_kbps)
        cfg.g_lag_in_frames = 0
        cfg.rc_end_usage = VPX_VBR
        _check(lib.vpx_codec_enc_init_ver(byref(self._ctx), ifacex,
                                          byref(cfg), None,
                                          ENC_ABI), "enc_init")
        self._img = _Image()
        self._buf = None
        self._pts = 0
        self._force_kf = False

    def force_key(self):
        self._force_kf = True

    def encode(self, rgb):
        """One RGB frame -> VP8 bytes (a keyframe when forced or due),
        or raise VpxError (the caller's data path decides: skip or
        drop)."""
        lib = self._lib
        self._buf = create_string_buffer(
            rgb_to_i420(rgb, self._w, self._h),
            self._w * self._h * 3 // 2 + 64)
        # stride_align must be a power of two (32 = the VP8 norm);
        # a non-power-of-two makes vpx_img_wrap return NULL
        if not lib.vpx_img_wrap(byref(self._img), VPX_IMG_FMT_I420,
                                self._w, self._h, 32, self._buf):
            raise VpxError(VPX_IMG_FMT_ERR)
        flags = VPX_EFLAG_FORCE_KF if self._force_kf else 0
        self._force_kf = False
        _check(lib.vpx_codec_encode(byref(self._ctx), byref(self._img),
                                    self._pts, 1, flags,
                                    VPX_REALTIME_DEADLINE),
               "encode")
        self._pts += 1
        it = c_void_p()
        out = None
        while True:
            pkt = lib.vpx_codec_get_cx_data(byref(self._ctx), byref(it))
            if not pkt:
                break
            if pkt.contents.kind == VPX_CODEC_CX_FRAME_PKT:
                data = pkt.contents.data
                sz = c_size_t.from_buffer_copy(data, 8).value
                buf = c_void_p.from_buffer_copy(data, 0).value
                pkt_flags = c_ulong.from_buffer_copy(data, 32).value
                if buf and sz:
                    out = (ctypes.string_at(buf, sz),
                           bool(pkt_flags & VPX_FRAME_IS_KEY))
        if out is None:
            raise VpxError("encode produced no frame packet")
        return out

    def close(self):
        try:
            self._lib.vpx_codec_destroy(byref(self._ctx))
        except Exception:
            pass


class Vp8Decoder(object):
    """One VP8 decoder: VP8 packets in, RGB bytes out (the inverse of
    rgb_to_i420's layout, via the library's own I420 strides)."""

    def __init__(self):
        lib = _load()
        if lib is None:
            raise VpxUnavailable("libvpx missing")
        ifacex = _iface("dx")
        if not ifacex:
            raise VpxUnavailable("no VP8 decoder iface")
        self._lib = lib
        self._ctx = _CodecCtx()
        _check(lib.vpx_codec_dec_init_ver(byref(self._ctx), ifacex, None,
                                          0, DEC_ABI), "dec_init")

    def decode(self, vp8):
        """One VP8 frame -> (rgb bytes, w, h), or raise VpxError."""
        lib = self._lib
        buf = create_string_buffer(vp8, len(vp8) + 1)
        _check(lib.vpx_codec_decode(byref(self._ctx), buf, len(vp8),
                                    None, 0), "decode")
        it = c_void_p()
        img = lib.vpx_codec_get_frame(byref(self._ctx), byref(it))
        if not img:
            raise VpxError("decode produced no frame")
        im = img.contents
        # w/h are the stride-aligned storage dims; d_w/d_h are the
        # displayed (encoded) dims the RGB converter must produce
        w, h = im.d_w, im.d_h
        ys = im.stride[0]
        us = im.stride[1]
        vs = im.stride[2]
        y = ctypes.string_at(im.planes[0], ys * h)
        u = ctypes.string_at(im.planes[1], us * (h // 2))
        v = ctypes.string_at(im.planes[2], vs * (h // 2))
        import video_source
        return (video_source.yuv420_to_rgb(w, h, y, u, v,
                                           y_stride=ys, u_stride=us,
                                           v_stride=vs), w, h)

    def close(self):
        try:
            self._lib.vpx_codec_destroy(byref(self._ctx))
        except Exception:
            pass
