# Niri Auto Tool v2.1 performance evidence

## Original environment and failure inventory

Base `637169ee47dff11a13d6de8377a40f1ee6c595da` (origin/main, PR 16)
contains Auto Chat v3 and the other eight tools. Its tree matches `a0e8dff`.
The old local main ended at PR 15. No benchmark runner was present.

Fedora 44 x86-64, Core i7-12700H (14 cores, 20 logical CPUs available),
15 GiB physical RAM, 7.8 GiB available at discovery, 8 GiB swap. PCI reports
Iris Xe and RTX 3060 Mobile. The sandbox exposes no DRI nodes. A separate
Weston 15.0.2 headless Wayland compositor at 1440×960 and a private D-Bus
session isolate GUI tests from desktop input, clipboard and running apps.
Default window 1220×800. Original GTK selects its own renderer. WebKitGTK
uses an ephemeral session, document viewer cache policy, disabled page cache
and a 140 MiB pressure limit. No claim about native Niri GPU or VRAM follows
from headless PSS. The earlier audit's 429–450 MiB idle and 245–271 MiB
sleep measurements are historical context only.

Python 3.14.10, GTK 4.22.5, Libadwaita 1.9.4, WebKitGTK 6.0 2.54.3,
websockets 15.0.1, Pillow 12.3, Poppler 26.01, FFmpeg 8.1.4, Tesseract
5.5.4. PyGObject, Playwright, Ghostscript, Node and psutil 7.2.2 are
available. Drive uses mocked endpoints. No new runtime dependencies.

`python3 -m unittest discover -s tests -v` in a temporary home with no
desktop sockets found 302 tests. Under socket restrictions 284 passed,
16 errored (13 loopback server, 3 Unix IPC), 1 display test skipped and
1 Hub test failed. With private Weston, dummy NIRI_SOCKET and local sockets
301 passed, 1 failed, 0 skipped in 26.148 s. The failing test
`test_controller_refresh_actions_and_macros` mocks UI calls but the imported
macro invokes core workspace and window functions directly. Its immediate
snapshot assertion also races the polling thread. Python compileall, Node
syntax and whitespace checks passed.

After isolating the macro's actual call sites and awaiting the async response,
302/302 passed in 25.769 s under the same private Weston setup. This is a
test isolation fix. No production behavior changed.

## Reproducing job measurements

Run from the source tree with the system Python and optional observer
dependency psutil. Keep reports outside the repository. Use a clean machine
and run one command at a time. `--root` can point to a different trusted
checkout with the same tool APIs. The default is one smoke run. Full mode
reverses case order on alternate trials. Stress runs ten processing loops
including PDF import, disk thumbnails and preview. Vault checks restart
after 100 alternating new and duplicate updates per size (3 in smoke).

```sh
python3 scripts/benchmark.py --out /tmp/smoke.json
python3 scripts/benchmark.py --mode full --out /tmp/original.json
python3 scripts/benchmark.py --mode full --jobs pdf media --workers 1 2 4 --out /tmp/workers.json
python3 scripts/benchmark.py --mode stress --out /tmp/stress.json
python3 scripts/benchmark.py --mode full --compare /tmp/original.json --out /tmp/after.json
```

Each job runs in a fresh temporary HOME and process. Fixture generation and
the sampler are outside the measured tree. Approximate 20 ms sampling plus
observer cost. Sum Linux PSS for the root and descendants, RSS may double
count. CPU is percent of one core over the sampled interval including job
setup and output verification. Short-lived children, memory peaks and final
writes can escape sampling. The kernel's write_bytes can be zero on tmpfs.
Disk delta measures logical temporary and output sizes above fixtures.
Voluntary context switches are a proxy, not an exact wakeup count.
Reports retain individual runs, medians, nearest-rank p95 and peaks.
Change is signed percent relative to nonzero matching medians.

### Original job medians, 3 runs

| Synthetic workload | Peak tree PSS MiB | Worker s | CPU % |
|---|---:|---:|---:|
| 8 A4 text pages, JPEG 300 DPI Clean Scan, 4 workers | 433.3 | 1.081 | 317.5 |
| 8 RGB PNG 4000×3000, WebP width 1920, 4 workers | 382.8 | 0.491 | 376.5 |
| 3840×2160, preprocessing and English OCR, PSM 6 | 86.3 | 0.217 | 95.1 |
| Vault, four sizes with reload | 70.5 | 7.428 | 99.6 |

PDF, Media and OCR results hashed identically across trials per tool.
Vault includes the synchronous controller and actual bridge serialization,
excluding JS execution and the OS clipboard. Each row uses the median of
three per-run p95 values. Logical file sizes are after the last update.

| Items × chars | p95 ms | JS bytes/update | File bytes |
|---|---:|---:|---:|
| 80 × 250 | 0.469 | 30,724 | 35,885 |
| 80 × 4096 | 1.729 | 338,484 | 343,645 |
| 500 × 4096 | 9.028 | 2,108,321 | 2,135,295 |
| 500 × 32760 | 65.704 | 16,440,821 | 16,467,795 |

### Native GTK and WebKit harness

Requires Weston, dbus-daemon, Linux local sockets and psutil. This harness
starts a fresh compositor, application, session bus and isolated profile each
time. No existing Wayland socket, clipboard, Niri instance or CDP endpoint
is used. Only the Python app tree counts toward RAM. Use trusted checkouts.

```sh
python3 scripts/bench_ui.py --out /tmp/gui-smoke.json
python3 scripts/bench_ui.py --mode full --renderers default cairo gl vulkan never cairo-never --out /tmp/gui.json
python3 scripts/bench_ui.py --mode stress --out /tmp/gui-stress.json
python3 scripts/benchmark.py --mode stress --jobs lifecycle --out /tmp/stop.json
```

Full mode runs each selection five times, reversing order on alternate
trials. Check the actual renderer name for GTK fallback. Interactive time
starts before launching Python and ends after ready and two animation frames.
Tab time spans a real DOM dock click through a double requestAnimationFrame
acknowledgement and a check of both the visible article and native view.
This approximates presentation latency. It excludes physical input latency.
Measure startup PSS five seconds after interactive, 27 switches at 200 ms
spacing, settle 4.5 s, idle 5 s, then explicit hidden sleep and activation.
An observer handshake freezes each boundary until the PSS read completes.
Active/idle JS counts cover native evaluate calls, excluding harness calls.

Smoke shortens settle times and uses nine switches. Initial smoke passed
on default, Cairo and WebKit NEVER, including wake. An earlier sample that
raced teardown was discarded. The private headless session reports missing
seat, portal and Vulkan surface warnings. These limit hardware conclusions.
Stress uses 500 switches, 30 one-minute idle periods, then 20 sleep cycles
with samples at 3, 12 and 30 s and five seconds of settling after each wake.
The separate lifecycle workload exercises 20 loopback Drop server lifetimes,
OCR cancel and controller shutdown against live stand-in processes. Smoke
verified two server lifetimes and reaping all four children.

## GTK and WebKit qualification, original tree

Five alternating Weston runs per request, 27 clicks each. All 810
navigations and 30 explicit wake checks passed. Times and PSS are medians
across runs. Tab latency is the median of the five within-run p95s.
Sleep here is at three seconds. CPU is percent of a single core.

| Requested | Actual GSK | Start MiB | Idle MiB | Sleep MiB | Interactive ms | Switch CPU % | Idle CPU % | Tab p95 ms | Wake ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| default | GL | 474.3 | 483.2 | 291.2 | 1442.3 | 53.6 | 19.9 | 68.6 | 583.8 |
| cairo | Cairo | 351.2 | 362.5 | 168.0 | 1087.4 | 25.1 | 4.2 | 70.6 | 619.0 |
| gl | GL | 452.9 | 460.6 | 266.5 | 1343.0 | 52.4 | 18.1 | 69.2 | 606.9 |
| vulkan | GL | 477.9 | 481.9 | 287.5 | 1450.4 | 52.6 | 21.7 | 68.7 | 587.0 |
| never | GL | 380.3 | 387.1 | 302.6 | 1377.8 | 34.1 | 4.6 | 58.0 | 499.1 |
| cairo-never | Cairo | 249.6 | 252.0 | 167.9 | 990.7 | 19.9 | 2.0 | 60.0 | 521.6 |

The Vulkan surface had no supported image format and fell back to GL.
NEVER requests WebKit software compositing only. Cairo plus NEVER reduced
idle PSS by 47.8%, switching CPU by 62.8% and tab p95 by 12.5%
relative to default here. WebKitWebProcess exited at sleep in all runs.
The main GTK process and network helpers remained. Three-second sleep PSS
still exceeds 150 MiB. These results justify an opt-in experiment only.
Native Niri hardware, real keyboard/pointer input and GPU allocations are
outside this seatless Weston run. No change to the system default.

### Opt-in rendering and rollback

Quit the whole app with Ctrl+Q before changing graphics settings. Run
`NIRI_AUTO_RENDERER=low-memory python3 main.py` to select Cairo and WebKit
NEVER for this app. Use `NIRI_AUTO_RENDERER=system` to restore system policy.
An explicit GSK_RENDERER wins. Existing WebKit compositing or DMA-BUF
overrides leave hardware policy to WebKit. No changes to desktop settings.
CLI commands bypass graphics setup. The launcher restores its environment
after first activation and keeps the WebKit policy on wake.

`python3 scripts/check_ui.py --renderer low-memory --out /tmp/ui-low` and
the same command with `system` and a different fresh directory exercise
the real launcher. The initial 1220×800 Auto Chat comparison across five
themes and both Glass and Matte produced 20 WebKit snapshots. Alpha ranges
matched by theme, Matte was fully opaque and the maximum per-channel mean
absolute RGB difference across pairs was 0.081 on a 0–255 scale. This
checks page contents, not physical display composition or input devices.

### Session retention and automatic sleep

The document acknowledges a short-lived sleep request before teardown.
Focus, reactivation or shutdown cancels an outstanding request. Draft form
values, scroll offsets and up to 30 Studio history steps remain in process
memory. No clipboard history, worker objects or password values are copied
into the suspension message. Shared source thumbnails stay on disk while
reachable from Undo or Redo. A dialog, password, unfinished edit, Studio
import, drag or missing response keeps the live view for safety. Native
jobs continue, and their current state is sent on wake. Crash recovery and
quitting the process do not provide draft persistence.

`python3 scripts/check_ui.py --natural --renderer low-memory --out /tmp/ui-sleep`
exercised the original 180 s GLib timeout after dispatching the inactive
handler on a hidden private window. Headless Weston lacks a physical seat.
The view slept after 180.71 s, the scheduled mock Chat worker survived two
activations without replacement, and stop joined it with zero sends.
The explicit cycle restored the selected Studio tab, selection, rotation,
deleted page via Undo, Redo, local plan times, JSON draft and template name.
A nonempty password prevented the next sleep.

`python3 scripts/bench_ui.py --mode settle --renderers cairo-never --out /tmp/settle.json`
is a single diagnostic cycle. Tree PSS was 167.6, 167.2 and 167.1 MiB
after 3, 12 and 30 s respectively. At 30 s the main process accounted for
144.6 MiB and the network process for 21.6 MiB. Web content was gone.
The app did not meet the sleep target in this diagnostic.

### A2 follow-up to the sleep gap

GTK still initialized graphics resources on Cairo. In a separate five-run
alternating comparison at 02df836, `--mode full --renderers cairo-never cairo-software`
isolates disabling GL and Vulkan in GDK alongside Cairo and WebKit NEVER.

| Median | Cairo + NEVER | Also GDK_DISABLE=gl:vulkan |
|---|---:|---:|
| Startup / idle PSS MiB | 249.7 / 252.3 | 212.3 / 215.0 |
| Sleep PSS MiB at 3 s | 167.9 | 130.6 |
| Active / idle CPU % | 19.92 / 2.19 | 19.91 / 1.99 |
| Interactive / wake ms | 941.5 / 518.1 | 921.6 / 511.1 |
| Tab p95 ms | 57.17 | 57.97 |

Sleep PSS fell a further 22.2% with 1.4% higher tab p95. The low-memory
launcher now takes that path only when it owns both graphics choices and
GDK_DISABLE is unset. The ten theme comparisons against system rendering
retained their alpha ranges and maximum channel mean error under 0.081.
This is an opt-in software rendering tradeoff. Dynamic graphics behavior
on native Niri remains unqualified.

### Shared admission control

With automatic Balanced limits in 4.2, three full runs of the original
PDF, Media and OCR fixtures gave identical per-tool SHA-256 outputs to
the original in every trial. Median PDF peak 237.8 MiB (−45.1%), 1.938 s
(1.79× original). Media 199.2 MiB (−48.0%), 0.899 s (1.83×).
OCR 86.5 MiB, 0.224 s. This trades throughput for lower concurrent memory.
Reservations approximate live Pillow buffers from dimensions or A4 and
DPI. Oversize PDF sheets, temporary external processes and codec internals
can exceed estimates. One large item runs alone even under pressure.

### PDF buffer lifetime

After dropping the redundant decoded RGB copy and releasing each scan
stage before the next filter, `--mode full --jobs pdf --workers 0 1 4`
gave the following three-run medians. All nine hashes matched the original.
An incomplete run encountered an exiting Poppler process during a /proc
I/O read. The sampler now checks liveness on access loss and propagates
access errors for live processes. Results below use the fresh complete run.

| Workers | Peak PSS MiB | Change vs original four | Seconds |
|---|---:|---:|---:|
| 1 | 69.3 | −84.0% | 3.585 |
| Auto (2) | 106.9 | −75.3% | 1.910 |
| 4 | 174.2 | −59.8% | 1.085 |

Existing vector extraction groups adjacent pages. Only explicit Clean Scan
and N-up rasterize PDF sheets here. Grayscale export keeps selectable text.

### Large PDF fixtures

`python3 scripts/large_pdf.py` generated A4 text and measured three real
Poppler trials each. Median import and three previews were 22.7 / 55.3 ms
for 100 pages and 62.1 / 60.7 ms for 500. Disk thumbnails used 111,386
and 572,986 bytes respectively. Each trial checked order, JPEG validity,
a single replaceable preview and complete directory removal. Timings exclude
DOM work. A blocked mock decode followed by 500 preview requests ran just
the first and last render and delivered only the latest token.

### Media images and codecs

With `--mode full --jobs media --workers 0 1 4` all nine batches produced
the original SHA-256. One worker took 1.637 s at 95.1 MiB, automatic two
0.862 s at 174.1 MiB (−54.5%), four 0.481 s at 331.8 MiB (−13.3%).
Four favors throughput and still exceeds the efficient memory target.
FFprobe requests selected fields, with 1 MiB of metadata and 8 KiB of
diagnostics read into Python at most. Temporary files can still consume
disk. Tests cover 16-bit TIFF, transparency, EXIF retention and removal,
AVIF fallback, real synthetic audio/video trims and live cancellation.

### Screen OCR

Three full 4K runs preserved the original text hash. Median peak 60.5 MiB
(−29.9%), 0.225 s (+3.7%). Orientation-free inputs skip an RGB copy.
Language discovery moves from startup to first OCR activation. A test
simulated 50 further requests with no extra subprocess and verified retry
after failure and rediscovery on model installation. Tesseract reported
eng and vie locally. The timed reference fixture uses English.

### Chat background work

A simulated one-minute scheduled wait now requires 6 waits instead of
240 at the old 250 ms cadence. Stop and resume interrupt the worker.
An absolute deadline is checked at most ten seconds apart to account for
clock changes. Pausing with no absolute stop waits for a signal. The
1.5 s Stop Guard cadence remains independent. With 50 simulated six-second
refresh ticks and an offline endpoint, only 7 discoveries ran. A manual
check immediately ran the eighth. No rule copies during these checks.
These are deterministic operation counts, not measured battery savings.

### Niri IPC

Nested Niri 26.04 on a private Weston display answered 300 consecutive
FocusedWindow requests on one socket at 0.013 ms median, 0.015 ms p95
and 2.44 ms aggregate Python CPU. A three-query Hub snapshot succeeded.
No query subprocesses on this path, previously up to five per second for
locked Click and three per Hub refresh. Click requests fresh focus before
each locked operation because event updates may arrive in parts. Hub uses
EventStream to invalidate snapshots only when visible. Socket tests cover
EOF, reconnection, invalid focus, teardown and offline macro refusal.
No real desktop input or measurements of GPU power.

### Vault persistence alone

Three full trials with the existing bridge gave 46.485 ms p95 at 500 ×
32760, down from 65.704 ms. Median peak rose to 86.9 MiB during overlapping
serialization. The writer retains one pending revision and retries transient
failure. The controller flushes on orderly exit. Abrupt power loss can lose
unflushed edits. Compact JSON remains compatible with version 1.

### Vault revision bridge

Three full trials with alternating new and duplicate captures, including
restart verification. Median peak 69.5 MiB. Timings include bridge encoding
and exclude DOM execution, as in the original. Search operates on full text
off GTK. Only previews cross on initial display and copy uses the native ID.

| Items × chars | p95 ms | Initial bytes | Mean bytes per update |
|---|---:|---:|---:|
| 80 × 250 | 0.066 | 29,560 | 495 |
| 80 × 4096 | 0.399 | 43,720 | 583 |
| 500 × 4096 | 0.467 | 272,182 | 586 |
| 500 × 32760 | 2.405 | 272,682 | 586 |

Worst p95 improved 96.3%. JSON still rewrites the file per flushed revision.
With the target met there is no measured need to migrate to SQLite.

### Configuration

A temporary round trip followed by 100 unchanged saves made zero JSON
encodes or replacements. A nested rule edit and a mode repair made one
each. The existing 400 ms UI debounce reads the live configuration and
shutdown removes the timer before flushing. Configuration stays version 2
and owner-only. A structural comparison still traverses the settings.

### Chat and Studio DOM

Three low-memory runs of scripts/check_ui.py --scale-test measured median
form dispatch through a WebKit DOM count of 78.57 ms for the first single
rule, 39.10 ms for 50 and 107.59 ms for 200. The first call includes cold
initialization. Initial preview dispatch dropped from N+1 calls to one.
Reordering the first rule to last preserved active textarea and selection.
Studio appended 100 cards in 47 ms and another 400 in 127 ms including
layout, excluding image decoding. Lazy images and keyboard-accessible DOM
remain in place. Large grids still incur initial layout cost.

### Drop and Drive

Two loopback SSE streams consumed two revisions with two public snapshot
builds instead of four. Stop closed both streams and evicted the frame.
Authorization is still checked per stream. LAN lists may lag by five seconds.
Mock Drive queue tests verified one browser launch and close, three page
closes and ordered output despite failure of the second document. Real
Drive and personal documents were excluded.

### Profile policy

| Profile | Automatic heavy workers | Drop thumbnail entries | Background sleep s | Connection timer s |
|---|---:|---:|---:|---:|
| Eco | 1 | 16 | 60 | 15 |
| Balanced (default) | 2 | 48 | 180 | 6 |
| Performance | 4 | 96 | 420 | 6 |

Eco opts into software rendering on next full launch. Explicit renderer
variables take priority. The worker selector overrides automatic limits,
subject to CPU and memory headroom. Existing jobs are allowed to finish,
and a larger pool can take effect at the next batch. Polling suppresses
inactive checks and backs off repeated failures. No output quality changes.

The preset menu includes automatic or manual workers, profile descriptions,
restart guidance and reset. Run python3 scripts/check_ui.py --profile-check
--out /tmp/profile-check with a fresh output path. Two separate processes
shared one isolated profile. The second restored Eco with two workers and
Cairo/NEVER. Existing installations default to Balanced.

### Mixed and repeated workloads

Run the DriveTests.test_mixed_offline_workflow integration test with
PYTHONPATH=tests. It combines PDF and Media export, real English OCR, 500
near-limit clips and reload, loopback upload, 50 worker policy changes,
mock Chat, three mock Click inputs with simulated Niri focus and two mock
Drive documents. It checks counts, content and zero final reservations.
The Hub stream and recovery have separate socket tests.

The stress job runner with --jobs lifecycle pdf media ocr vault reaped
40/40 stand-in processes during cancellation and shutdown, stopped 20
loopback servers and ran ten loops each of PDF (106.4 MiB peak), Media
(173.6 MiB) and OCR (62.9 MiB). This is a repeated workload peak, not
the three-trial reference. Vault peak was 61.0 MiB.

### Extended Eco run

Run `python3 scripts/bench_ui.py --mode stress --renderers eco --out "$tmp/stress.json"` with a fresh path. All 500 switches were verified (median 34.1 ms, p95 61.8 ms). PSS 184.4 at switch 100, 192.3 at 500, 181.3 settled and 178.8 MiB after 30 real idle minutes. Idle CPU 0.035%, zero JS payload, writes or new observed processes. All 20 wakes restored Media (median 535 ms, p95 553 ms), median teardown 8.8 ms. Web process absent at all 60 sleep samples, median PSS at 3/12/30 seconds 105.2/104.5/104.5 MiB.

PSS and USS stepped up together late in the run. From cycles 5 to 20 sleep PSS rose 104.0 → 129.6 and wake 168.8 → 213.4 MiB. RSS stayed 277.6 → 277.8 and 443.0 → 442.8 respectively, consistent with a change in page sharing, cause unconfirmed. Cycles 15 → 20 PSS stabilized at 130.3 → 129.6 and 213.6 → 213.4. FDs stable 90 asleep / 176 awake, processes 5 / 11, sleeping threads 21. No sustained rise in this sample. This cannot rule out all leaks.

## Final paired comparison (14 December 2026)

Use the same host and observer dependencies as above, plus Weston and D-Bus. From the repository root, run one comparison at a time.

```sh
tmp=$(mktemp -d)
mkdir "$tmp/original"
git archive 637169ee47dff11a13d6de8377a40f1ee6c595da | tar -x -C "$tmp/original"
python3 scripts/compare_profiles.py --original "$tmp/original" --out "$tmp/comparison.json"
```

Fresh private homes, alternating forward and reverse order. Five full UI trials per case, three full trials per job and case, 68 trials total. Each row is the median of run statistics. Times and CPU pertain to the workloads defined above. PSS in MiB, CPU as percent of one logical CPU, sleep at 3 seconds. Positive improvement means a lower Eco result. All PDF, Media and OCR digests matched the original, and Vault round trips matched. Profiles apply actual rendering and admission policies. Vault uses the same storage path across policies. Use this paired baseline for comparisons since shared pages and host load vary between sessions.

| Metric | Original | Eco | Balanced | Performance | Improvement |
|---|---:|---:|---:|---:|---:|
| ui startup_pss | 463.405 | 204.532 | 462.599 | 462.034 | +55.863% |
| ui idle_pss | 465.212 | 209.026 | 463.309 | 465.359 | +55.069% |
| ui sleep_pss | 274.918 | 124.180 | 274.811 | 274.895 | +54.830% |
| ui interactive_ms | 1536.981 | 944.316 | 1451.575 | 1441.082 | +38.560% |
| ui active_cpu_pct | 35.419 | 25.282 | 35.253 | 35.454 | +28.619% |
| ui idle_cpu_pct | 10.575 | 0.998 | 10.575 | 10.374 | +90.560% |
| ui tab_p95_ms | 67.700 | 70.018 | 67.891 | 64.930 | -3.424% |
| ui hibernate_median_ms | 5.121 | 11.273 | 11.326 | 12.151 | -120.128% |
| ui wake_median_ms | 614.371 | 532.649 | 613.133 | 632.290 | +13.302% |
| ui active_js_bytes | 891.000 | 1877.000 | 1877.000 | 1877.000 | -110.662% |
| ui idle_voluntary | 420.000 | 143.000 | 420.000 | 425.000 | +65.952% |
| pdf peak_pss | 444.547 | 60.888 | 99.237 | 173.751 | +86.303% |
| pdf seconds | 1.143 | 3.854 | 2.052 | 1.152 | -237.135% |
| pdf cpu_pct | 310.307 | 94.231 | 174.884 | 311.322 | +69.633% |
| media peak_pss | 384.268 | 94.223 | 173.217 | 331.008 | +75.480% |
| media seconds | 0.523 | 1.795 | 0.931 | 0.492 | -243.014% |
| media cpu_pct | 367.343 | 99.236 | 192.149 | 371.629 | +72.985% |
| ocr peak_pss | 90.281 | 60.893 | 60.407 | 60.417 | +32.552% |
| ocr seconds | 0.230 | 0.221 | 0.224 | 0.227 | +3.904% |
| ocr cpu_pct | 86.321 | 93.417 | 91.536 | 86.126 | -8.220% |
| vault peak_pss | 69.924 | 60.479 | 65.745 | 68.215 | +13.507% |
| vault seconds | 7.971 | 0.414 | 0.404 | 0.412 | +94.806% |
| vault cpu_pct | 99.235 | 100.067 | 99.648 | 99.594 | -0.839% |
| vault v500_32760_p95_ms | 69.252 | 2.168 | 2.163 | 2.149 | +96.869% |
| vault v500_32760_bytes_per_update | 16440820.500 | 586.440 | 586.440 | 586.440 | +99.996% |

Eco met the memory targets including 86% lower PDF and 75% lower Media peaks. Serial processing increased batch duration by about 3.4×. Four workers brought throughput close to original at a cost of 331 MiB Media PSS. Balanced fits both heavy targets here. System rendering retained most GUI memory in both non-Eco profiles. The earlier renderer sweep and 30-second samples identify graphics initialization as a large contributor. Keep software rendering optional pending hardware testing.

Eco tab p95 increased 2.3 ms over original, within one 60 Hz frame. Hibernate took about 6 ms more to capture recoverable state. Short navigation emitted 986 additional JS bytes, while the large Vault update fell by over 99.99%. Voluntary switches are a proxy, not hardware wakeups. OCR CPU utilization increased in Eco while elapsed time fell slightly. Utilization does not establish energy savings. No guarantee for other workloads or hardware.

### UI reproduction and limitations

Use fresh output directories with the same private display dependencies. Each command owns its own Weston and D-Bus. All 126 matrix cases checked visible article, opacity, scale and document width. The harness finishes viewIn for screenshots because seatless WebKit sometimes captured frame zero. This does not measure animation smoothness. Inspected representative screenshots, modal focus, selected palette row, loading controls and toast, and all five themes in both glass modes. Synthetic DOM events and rule handlers cannot qualify a physical pointer, OS file drop, screen reader or native GPU.

```sh
tmp=$(mktemp -d)
for scale in 1 2; do
  python3 scripts/check_ui.py --renderer low-memory --matrix "$scale" --out "$tmp/layout-$scale"
done
python3 scripts/check_ui.py --renderer low-memory --actions --out "$tmp/actions"
python3 scripts/check_ui.py --renderer low-memory --out "$tmp/themes"
python3 scripts/check_ui.py --profile-check --out "$tmp/profiles"
```
