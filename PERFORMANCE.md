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
