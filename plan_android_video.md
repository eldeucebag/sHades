# plan_android_video.md — M5: Android video capture

Claims the videochat plan's M5 (`plan_videochat.md` §6): video tracks
on Android. Android voice already ships; this is the capture layer.

Everything here follows the house laws: jnius and the Android classes
are OPTIONAL runtime imports (a missing wheel HIDES its control, never
crashes the app import); every Python-side behavior is battery-driven;
anything that cannot be verified without a device is labeled as such
and lands only when it can be.

## Status

- [x] Ground floor (this stage): the YUV_420_888 -> RGB converter with
  its battery (`tests/test_video_android.py`). Pure Python — no numpy
  on the p4a lane. This is the load-bearing math for the camera
  adapter; either camera design consumes it.
- [ ] Camera adapter (`AndroidCameraSource`): the pyjnius choreography
  around CameraX ImageAnalysis. The Python-side state machine (lazy
  open on the pacer thread, latest-frame slot, dedupe, backoff, close)
  is specified below and lands with a fake-jnius battery; the
  `_build_pipeline()` JNI half needs an on-device receipt.
- [ ] Screen adapter (`AndroidScreenSource`): MediaProjection +
  VirtualDisplay + ImageReader. The consent flow (an Activity result
  started from the panel tap) is device-only work.
- [ ] Panel gating: on Android, `cam_available()`-style gates answer
  for the Android paths (jnius + the CameraX classes resolvable); the
  desktop mss/cv2 gates answer False.
- [ ] buildozer wiring: `FOREGROUND_SERVICE_MEDIA_PROJECTION`,
  `POST_NOTIFICATIONS` (API 33), `android.gradle_dependencies` for the
  CameraX artifacts — added together with the adapters, so no APK
  carries dead weight.

## Camera adapter design (CameraX ImageAnalysis via pyjnius)

Why CameraX: the app already ships pyjnius; CameraX handles the camera
lifecycle (open/close/reopen) and hands frames to a callback. Kivy's
own camera providers deliver GL textures, which the engine's pacer
thread cannot read (no GL context off the Kivy thread).

Shape (mirrors `_Cv2Grabber`'s contract):

- `AndroidCameraSource(index=0, quality, max_w, max_h)` — the same
  constructor contract as `CameraSource`; `poll() -> jpeg bytes or
  None`; `close()`.
- Lazy `_open()` on the pacer thread: autoclass the CameraX classes,
  get the `ProcessCameraProvider` (a ListenableFuture —
  `addListener(runnable, main_executor)` with a `PythonJavaClass`
  Runnable), bind the `ImageAnalysis` use case with a `ResolutionSelector`
  targeting ~320x240, register an `ImageAnalysis.Analyzer` implemented
  as a `PythonJavaClass`.
- The analyzer's single entry point is `on_frame(...)` on the source:
  it keeps ONLY the latest frame (a slot swap; CameraX backpressures by
  dropping — exactly what the fps ladder wants).
- `poll()`: slot empty -> None; else convert YUV -> RGB
  (`yuv420_to_rgb`), downscale, dedupe (the same hash-skip as
  `ScreenSource`), encode JPEG at the current quality.
- Dead-capture path: any pipeline exception closes and backs off
  (`CAM_RETRY_S`), the same as the desktop grabber.

Known risks, stated plainly:

1. **The YUV conversion is pure Python.** At 320x240 that is ~77k
   pixels/frame; measured CPython cost lands on-device in the first
   session (the battery pins correctness at 64x48, not speed). If it
   is the bottleneck, the documented fallbacks are: drop the analysis
   resolution to 160x120 (the downscale is upstream anyway), or switch
   the use case to `ImageCapture` stills (native JPEG, no conversion,
   one-shot cadence instead of continuous).
2. **pyjnius interface callbacks.** `PythonJavaClass` implementing
   `ImageAnalysis.Analyzer` and `Runnable` is the standard p4a recipe
   pattern, but the exact signatures ride the installed pyjnius
   version — written against the device, not guessed from a chair.
3. **The provider future is async.** `_open()` returns before the
   camera is really up; frames arrive when they arrive, and the pacer
   simply sees empty ticks (the same degraded-ticks contract as every
   source).

## Screen adapter design (MediaProjection)

- The panel tap starts `MediaProjectionManager.createScreenCaptureIntent()`
  through the p4a Activity; the result (resultCode + data Intent)
  arrives in `onActivityResult` — the app already holds the Activity
  (the softinput frame meter pattern in `kivy_client.py`).
- With the grant: `getMediaProjection(resultCode, data)` ->
  `createVirtualDisplay` + `ImageReader` (a Surface the reader feeds);
  the adapter polls `reader.acquireLatestImage()` -> RGBA -> PIL ->
  JPEG. `ImageReader.setOnImageAvailableListener` is optional; the
  pacer polls — one less callback interface.
- The projection lives in a foreground service (API 33 requires
  `FOREGROUND_SERVICE_MEDIA_PROJECTION` + the notification); the
  service is the one piece that must exist before ANY of this can be
  exercised on a device.
- Track stop / voice leave closes the virtual display and stops the
  projection — `stop_track()`'s existing teardown contract.

## Verification strategy

1. Batteries for everything Python-side (the converter, the source
   state machines via injected fakes — the fake-cv2 pattern in
   `tests/test_video_source.py`).
2. The CI APK build proves the gradle/permission wiring compiles.
3. The on-device receipt is the only proof for: the consent flow, the
   real CameraX frame cadence, the conversion's real cost, and the
   MediaProjection lifecycle. Until then, nothing in this file is
   claimed working on a phone.
