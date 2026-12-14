MODE: SELF_CODER
NEW_TOOLS_CREATED: 4/4

# Niri Auto Tool — v2 Evolution Progress

## Round 1 — Core Optimization & Dock v2 + Ctrl+K
- [x] DONE 1.1 Persist PDF Studio & Local Drop directories in config
- [x] DONE 1.2 Multi-threaded PDF Studio image export
- [x] DONE 1.3 Optimize ydotool click batching to reduce subprocess spawning
- [x] DONE 1.4 Tab-scoped UI rendering & pause background animations on window blur
- [x] DONE 1.5 Upgrade Dock v2 (smooth sliding glass pill, overflow-safe track, Ctrl+K Command Palette)

## Round 2 — Auto Chat & Auto Click v2
- [x] DONE 2.1 Auto Chat: target Discord channel lock
- [x] DONE 2.2 Auto Chat: Regex Stop Guard
- [x] DONE 2.3 Auto Chat: Pause/Resume preserving counters & `{rand_num:min-max}` variable
- [x] DONE 2.4 Auto Click: Niri focused-window lock (`niri msg -j focused-window`)
- [x] DONE 2.5 Auto Click: Double-click / Hold / Auto Key modes

## Round 3 — Drive Download & PDF Studio v3
- [x] DONE 3.1 Drive Download: multi-link queue, per-page retry on network error, page range selection
- [x] DONE 3.2 PDF Studio: Clean Scan / Grayscale filter
- [x] DONE 3.3 PDF Studio: PDF password protect / unlock via `gs`
- [x] DONE 3.4 PDF Studio: N-up merge (2-in-1 / 4-in-1) & insert blank page

## Audit 1 (After Round 3)
- [x] DONE A1 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 4 — Local Drop v3
- [x] DONE 4.1 Image/PDF preview thumbnails
- [x] DONE 4.2 1-tap Clipboard sync
- [x] DONE 4.3 PIN protection / connection approval mode for public Wi-Fi

## Round 5 — New Tool #1: Image / Media Studio (NEW_TOOLS_CREATED -> 1/4)
- [x] DONE 5.1 Batch image compress/convert (PNG/JPG/WebP/AVIF), resize, strip EXIF
- [x] DONE 5.2 Lightweight video/audio trim & compress via `ffmpeg`
- [x] DONE 5.3 Liquid Glass UI + VI/EN i18n + 1-tap bridge to Local Drop & PDF Studio

## Round 6 — New Tool #2: Screen OCR & Quick Snip (NEW_TOOLS_CREATED -> 2/4)
- [x] DONE 6.1 Wayland snip/fullscreen/clipboard OCR backend (grim + slurp + tesseract)
- [x] DONE 6.2 Liquid Glass OCR UI + Re-OCR + history + tool bridges

## Audit 2 (After Round 6)
- [x] DONE A2 Full audit: RAM/perf check, 8-tab Dock & Liquid Glass polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 7 — Deep Performance & Liquid Glass Polish
- [x] DONE 7.1 Deep RAM & resource optimization (prune orphan studio thumbs, bound drop rate-limit map, debounce log filter)
- [x] DONE 7.2 Liquid Glass & motion polish (specular sheen, tactile press states, dock scroll fade, theme/motion audit)

## Round 8 — New Tool #3: Clipboard Vault & Quick Snippets (NEW_TOOLS_CREATED -> 3/4)
- [x] DONE 8.1 Persistent encrypted-perm vault, dedupe/pin/search, snippet templates & Wayland watcher
- [x] DONE 8.2 Liquid Glass Vault UI (`Ctrl+8`), Command Palette & Local Drop bridge

## Round 9 — Startup Speed, UX Depth & Edge-Case Hardening
- [x] DONE 9.1 Lazy heavy-module imports & faster startup + PDF Studio / Drive edge-case polish
- [x] DONE 9.2 Auto Chat / Auto Click ergonomics, quick profiles & accessibility polish

## Audit 3 (After Round 9)
- [x] DONE A3 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 10 — New Tool #4 (Final Cap 4/4): Niri Workspace & Window Hub
- [x] DONE 10.1 Niri IPC workspace/window snapshot, safe compositor actions & persistent macro backend
- [x] DONE 10.2 Liquid Glass Niri Hub UI (`Ctrl+9`), Command Palette, VI/EN i18n & tests

## Round 11 — Deep RAM Optimization & Existing Tool Depth
- [x] DONE 11.1 WebView & background timer/state diffing RAM reductions + Local Drop/Media edge-case polish
- [x] DONE 11.2 PDF Studio / Screen OCR / Clipboard Vault depth & keyboard workflow upgrades

## Round 12 — Liquid Glass Motion, Contrast & Accessibility Polish
- [x] DONE 12.1 Micro-interactions, theme contrast audit (Matcha Light + dark themes) & reduced-motion polish

## Audit 4 (After Round 12)
- [x] DONE A4 Full audit: RAM/perf check, 10-tab Dock & Liquid Glass polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 13 — Core Imaging RAM Closure & Dark-Theme OCR Accuracy
- [x] DONE 13.1 Explicitly close intermediate PIL images across PDF Studio, Media Studio, and Screen OCR
- [x] DONE 13.2 Auto-invert dark-mode screenshots in Screen OCR preprocessing + tests

## Round 14 — Local Drop & Clipboard Vault Memory & Recovery Hardening
- [x] DONE 14.1 Clear Local Drop thumb cache on stop, close thumbnail intermediates & harden Vault recovery/templates

## Round 15 — Auto Chat / Drive / Niri Hub Depth & Liquid Glass Polish
- [x] DONE 15.1 Edge-case & ergonomics polish across Auto Chat, Drive, Niri Hub & Liquid Glass micro-interactions

## Audit 5 (After Round 15)
- [x] DONE A5 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 16 — Core Robustness, Drive & Network/CDP Memory Depth
- [x] DONE 16.1 Harden Drive PDF page-image handling & PDF Studio corrupted-input/unlock feedback
- [x] DONE 16.2 Harden Local Drop HTTP payload bounds & Vesktop CDP reconnect/resource cleanup

## Round 17 — UI Smoothness, State Diffing & Keyboard Ergonomics
- [x] DONE 17.1 Zero-churn state diffing & cached DOM updates in `renderHero`, `renderRules` & `ocr` settings
- [x] DONE 17.2 Accessibility cues, Help shortcut clarity & Command Palette keyword polish

## Round 18 — Liquid Glass Elevation, Dark-Theme Contrast & Motion Polish
- [x] DONE 18.1 Unified Liquid Glass border/elevation contrast across dark themes & reduced-motion polish

## Audit 6 (After Round 18)
- [x] DONE A6 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 19 — Config Atomicity, AutoClick & IPC Reliability Hardening
- [x] DONE 19.1 Atomic `0600` config persistence in `core/config.py` + crash-safety tests
- [x] DONE 19.2 AutoClick `hold` press guard, `stdin=DEVNULL` on `ydotool` & clean `IPCServer.stop()` thread join

## Round 20 — Frontend Tick Smoothness & Zero-Churn State Diffing
- [x] DONE 20.1 Zero-churn DOM updates for `renderDrive`, `renderChannelLock`, and `renderGuard` in `ui/web/app.js`

## Round 21 — Liquid Glass Micro-Interactions & Responsive Edge Polish
- [x] DONE 21.1 Narrow-viewport / Niri split-tile layout & focus-ring contrast polish across all 5 themes

## Audit 7 (After Round 21)
- [x] DONE A7 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 22 — Core Memory, Subprocess & Concurrency Polish
- [x] DONE 22.1 Bound PDF Studio preview cache / temp cleanup & Drive downloader browser context shutdown resilience
- [x] DONE 22.2 Media Studio `ffprobe` / `ffmpeg` pipe & thread cleanup hardening

## Round 23 — UI Memory Leak Prevention & Tab Lifecycle Smoothness
- [x] DONE 23.1 Event listener / timer & lightbox image URL release on WebView cleanup and Studio reset

## Round 24 — Liquid Glass Motion & Visual Consistency Polish
- [x] DONE 24.1 Smooth focus/popover elevation & dark-theme hairline border refinements

## Audit 8 (After Round 24)
- [x] DONE A8 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 25 — Controller Lifecycle, Watcher & Resource Cleanup
- [x] DONE 25.1 Harden `ClipboardWatcher` early-stop pipe/wait cleanup & controller `GLib.idle_add` lifecycle guards (`ui/ocr.py`, `ui/media.py`)
- [x] DONE 25.2 Harden `NiriMacroStore` atomic `0600` persistence & IPC cleanup (`core/niri_hub.py`, `ui/niri_hub.py`)

## Round 26 — Frontend State Diffing & Media/OCR Smoothness
- [x] DONE 26.1 Eliminate `JSON.stringify` diffing in `ui/web/media.js` & tighten `ui/web/ocr.js` preview/history DOM updates

## Round 27 — Liquid Glass Contrast, Elevation & Micro-Interaction Polish
- [x] DONE 27.1 Refine Media/OCR/Niri/Vault focus rings, active control contrast & reduced-motion transitions across all 5 themes

## Audit 9 (After Round 27)
- [x] DONE A9 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 28 — Core Imaging & Subprocess Pipe Hygiene
- [x] DONE 28.1 Close alpha channel PIL intermediate in `core/screen_ocr.py` `_flatten_on_white` & guard `_run_command` pipe close
- [x] DONE 28.2 Harden `core/auto_click.py` & `core/vesktop_cdp.py` edge-case timeouts & cleanup

## Round 29 — Local Drop Zero-JSON Diffing & Thumbnail Memory Hygiene
- [x] DONE 29.1 Replace remaining `JSON.stringify` diffing in `ui/web/drop.js`, release old thumb `src` & guard redundant DOM writes

## Round 30 — Liquid Glass Elevation & Keyboard Accessibility Polish
- [x] DONE 30.1 Refine Local Drop / Clipboard Vault / Auto Chat card transitions, hairline borders & keyboard focus contrast across all 5 themes

## Audit 10 (After Round 30)
- [x] DONE A10 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 31 — IPC, Local Drop & Core Edge-Case Hardening
- [x] DONE 31.1 Harden `core/ipc.py` stale-socket race handling & `core/local_drop.py` error/cleanup edge cases
- [x] DONE 31.2 Harden `ui/window.py` hibernation/shutdown edge cases & controller teardown order

## Round 32 — Frontend Accessibility, Keyboard Navigation & Render Efficiency
- [x] DONE 32.1 Audit `ui/web/vault.js` and `ui/web/niri_hub.js` DOM write guards, focus preservation & empty-state ergonomics

## Round 33 — Liquid Glass Motion, Print/Scroll & Theme Contrast Polish
- [x] DONE 33.1 Polish Matcha Light & dark-theme hairline contrast, scrollbars and interactive states across remaining controls

## Audit 11 (After Round 33)
- [x] DONE A11 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 34 — Studio & Local Drop Controller Lifecycle Polish
- [x] DONE 34.1 Close blank-page PIL buffer with `closing()` in `ui/studio.py`, add `Gio.Cancellable` dialog cancellation & localize picker titles
- [x] DONE 34.2 Return `False` from `LocalDropController._on_server_event`, guard `push_state` on closing & cancel open file dialogs on `stop()`

## Round 35 — Studio & Core UI Zero-Churn DOM Write Guards
- [x] DONE 35.1 Guard redundant DOM writes in `ui/web/studio.js` `summary()` / `renderPasswordControls()` and `ui/web/app.js` `renderStats()`

## Round 36 — Liquid Glass Input, Switch & Scrollbar Contrast Polish
- [x] DONE 36.1 Refine custom switches, inputs, disabled states & Matcha Light contrast in `ui/web/style.css`

## Audit 12 (After Round 36)
- [x] DONE A12 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Round 37 — Idle Callback Return Hygiene & Window Lifecycle Guards
- [ ] 37.1 Ensure `GLib.idle_add` callbacks in `ui/window.py` (`drive_event`, `event`, `log`, `publish`) and `ui/studio.py` (`_prune_thumbs`) return `False` explicitly + tests
- [ ] 37.2 Audit `ui/window.py` timer/polling/hibernation closing guards & error recovery edge cases

## Round 38 — Frontend DOM Write Guards for Chat Rules, Drive & Studio Preview
- [ ] 38.1 Guard redundant DOM writes in `ui/web/app.js` (`renderChannelLock`, `renderGuard`, `renderRules`, `renderDrive`) and `ui/web/studio.js` (`updatePreview`, `updateBadges`, `renderStatusAndMessage`)

## Round 39 — Liquid Glass Popover, Help & Dialog Contrast Polish
- [ ] 39.1 Polish popover panel, dialog/toast rim highlights, help card borders & Matcha Light contrast in `ui/web/style.css`

## Audit 13 (After Round 39)
- [ ] A13 Full audit: RAM/perf check, Liquid Glass UI polish, dead code cleanup, VI/EN i18n check, README & PROGRESS update

## Auto Chat v3 — Rounds 40–45 (independent of Rounds 37–39)
- [x] 40. Offline timeline simulation for up to ten messages with preflight validation.
- [x] 41. Rule drag-and-drop and keyboard-accessible reorder buttons.
- [x] 42. Session-only local start and stop times, cancellation and pause handling.
- [x] 43. Sequential mode, parallel default and session counters.
- [x] 44. Per-preset message templates and validated append-only JSON exchange.
- [x] 45. VI/EN controls, documentation and offline scheduler/controller tests.
- [ ] Verify native WebKit rendering and Vesktop integration manually. Automated checks use simulated endpoints.

# Niri Auto Tool v2.1 — Performance & Efficiency

```
MODE: AUTONOMOUS_PERFORMANCE_ENGINEERING
TARGET_BRANCH: perf/v2.1-performance-efficiency
TOTAL_PHASES: 14
CURRENT_PHASE: 13
CURRENT_TASK: complete
LAST_COMPLETED_TASK: A7
LAST_VERIFIED_PUSH: fdad5256a9439ae7e7124eb77c6c7cfb9d39b5b5
PENDING_TASKS: none in automated scope, see manual qualifications below
KNOWN_BLOCKERS: native GPU, physical hover, desktop file drops, screen reader and live integrations unverified
```

States are [ ] pending, [~] active, [x] verified and [!] blocked.
Historical rounds above refer to v2. Audit IDs below are local to v2.1.
Each audit covers the preceding pair's diff, acceptance evidence, regression
and integration tests, Python/JS syntax, whitespace, resource ownership,
cancellation, privacy, compatibility, bilingual UI, dependencies and measurements.
Git history and the remote ref take precedence over the last recorded push.

- [x] 0.1 Verify base, inventory tools, run baseline and record roadmap in PROGRESS.md and PERFORMANCE.md. Clean 637169e, Python and JS syntax clean, Weston 301/302 passed. One known Hub failure.
- [x] 0.2 Isolate Niri macro test and verify the complete baseline suite. tests/test_niri_hub.py now waits for delivery and asserts both mocked macro targets. Private Weston 302/302 passed, Node and compileall clean.
- [x] 1.1 Isolated process-tree sampler, job fixtures, JSON statistics and comparison. scripts/benchmark.py, bench_jobs.py and tests/test_benchmark.py. Three tests, smoke comparison and 3 full trials passed. PDF 433.3 MiB, Media 382.8, OCR 86.3, large Vault p95 65.704 ms. Sampling limits in PERFORMANCE.md.
- [x] 1.2 WebKit timing, renderer matrix and repeatable stress workloads. scripts/bench_ui.py and ui_workload.py exercised 9 tabs and wake under 3 policies. Lifecycle smoke reaped 4/4 stand-ins, sampler tests 3/3. Full stress scheduled in phase 11. See PERFORMANCE.md for scope.
- [x] A1 Baseline and measurement audit. Reviewed 637169e..f81424b and harness changes. Added 100-switch checkpoints before the 75 s timeout and scoped interrupted job cleanup to its process group. Weston 305/305 incl. VI/EN, motion, IPC and cancellation. Python/JS and diff clean. Smoke PDF/OCR outputs verified. Synthetic profiles only, no app, config, UI or runtime dependency change.
- [x] 2.1 Compare native GTK renderers and WebKit acceleration over alternating runs. PERFORMANCE.md records 5 × 6 native Weston runs, 810 switches, 30 wakes and 3/3 sampler tests. Cairo+NEVER lowered idle PSS 47.8%, CPU during navigation 62.8%. Vulkan fell back to GL. No native Niri conclusion.
- [x] 2.2 Opt-in pre-GTK selection, environment precedence, fallback and visual checks. niri_auto_tool/cli.py, rendering.py and ui/window.py. 5/5 policy tests and scripts/check_ui.py launch checks passed. Twenty Weston renders, matching alpha. Low-memory is opt-in with restart. See PERFORMANCE.md.
- [x] 3.1 Preserve drafts, navigation and Studio history across safe suspension. ui/window.py and web modules now wait for in-memory session data. scripts/check_ui.py on both renderers restored Chat timing/JSON/name, selected Studio tab, deleted page, selection, rotation and Undo/Redo. Password veto passed. tests/test_web.py 40 passed + display test skipped locally, Studio Node test passed. Dialogs and unsafe edits keep the WebView alive.
- [x] 3.2 Verify automatic and explicit transitions, teardown, callbacks and workers. ui controllers skip sleeping snapshots, reject stale callbacks and retire poll/tick sources. scripts/check_ui.py measured 180.71 s natural timer with a scheduled mock, zero sends. Full regression 311/311 plus 3 focused lifecycle tests. scripts/bench_ui.py --mode settle reports 167.1 MiB at 30s with Cairo+NEVER.
- [x] A2 Rendering and lifecycle audit. Reviewed changes since bd255de. niri_auto_tool/rendering.py skips unused graphics initialization only in opt-in mode. Ten alternating trials reduced sleep PSS 167.9→130.6 MiB. scripts/check_ui.py and tests/test_rendering.py cover graphics settings, alpha, sleep and activation. Weston 315/315, syntax, diff, cancellation, VI/EN and compatibility passed. No new dependency or draft persistence. Physical seat and Niri GPU unverified.
- [x] 4.1 Shared adaptive memory and CPU budget with cancellation and fairness. core/resources.py shares FIFO reservations across tools using CPU count, available RAM, visible cgroup limits and Linux pressure. tests/test_resources.py 5/5 including cancellation, mixed waiters and live changes. Python/JS syntax clean. Estimates are conservative, not hard RSS limits. One large item may proceed alone.
- [x] 4.2 Integrate bounded heavy work, previews and worker limits. core/{pdf_studio,media_studio,screen_ocr}.py and ui/{ocr,studio}.py share reservations. OCR previews run off GTK. PDF cancellation test limits 500 pages to two submissions. 122 tests passed, syntax clean. Three full trials matched original hashes. Balanced PDF −45.1%, Media −48.0% PSS, 1.79× and 1.83× elapsed.
- [x] 5.1 Reduce scan buffers, bound PDF work and verify vector and image quality. core/pdf_studio.py releases scan stages promptly and reuses RGB pixels. 39 Studio tests incl. EXIF, alpha, passwords, N-up and vector text plus 4 sampler tests passed. scripts/benchmark.py handles /proc exit races. Nine full exports hash-identical. Balanced peak 106.9 MiB, 1.77× original time.
- [x] 5.2 Profile large imports, thumbnails, undo and interrupted exports. ui/studio.py coalesces preview requests and waits for writers off GTK. core/pdf_studio.py renames staged thumbs. scripts/large_pdf.py verified 100/500-page import (22.7/62.1 ms), preview and cleanup. 45 Python tests, Node Studio history and syntax passed. DOM profiling follows in 9.1.
- [x] A3 Scheduling and PDF audit. Reviewed 45d734f..59eeb9b and cancellation boundaries. core/pdf_studio.py cancels all job types before publication on shutdown, tests/test_pdf_studio.py checks split rollback. ui/studio.py drops forced collection. Weston 324/324, Node history, syntax and whitespace passed. No dependency, configuration, UI label or password handling changes. Balanced PDF 106.9 MiB, Media 199.2. Running Poppler/GS commands finish or time out before cooperative exit.
- [x] 6.1 Media decode lifetime, subprocess bounds and quality checks. core/media_studio.py avoids unneeded transpose copies, limits codec reads and reaps helpers. ui/media.py cancels probes on close. 43 tests passed incl. synthetic video/audio, EXIF, alpha, TIFF and cancellation. Three trials per limit hash-identical. Balanced 174.1 MiB, four workers 331.8 MiB.
- [x] 6.2 OCR capabilities, preprocessing, subprocess and preview lifetime. core/screen_ocr.py and ui/{ocr,window}.py defer discovery, invalidate on binary/model changes and release intermediate pixels. tests/test_screen_ocr.py plus lifecycle/web 85 passed and one display check skipped without Weston. Three 4K hashes matched at 60.5 MiB. UI preview cleanup waits off GTK.
- [x] 7.1 Interruptible Chat scheduling and adaptive connection discovery. core/vesktop_cdp.py uses interruptible waits, ui/window.py backs off disconnected probes. tests/test_chat_plan.py, test_rules_drive.py, test_web.py and lifecycle 86 passed, one display check skipped. Simulated minute 6 waits, five minutes offline 7 discoveries. Guards, locking and manual checks preserved. No live endpoints.
- [x] 7.2 Fail-closed Click focus monitoring and Hub IPC, refresh and recovery. core/niri_ipc.py, autoclick.py and Hub controllers validate focus, coalesce events and reconnect. 91 tests passed including broken pipe and macro refusal. Nested Niri 300 reads at p95 0.015 ms. No desktop input.
- [x] A4 Media, OCR and background audit. Reviewed 2360357..313a8e2. ui/niri_hub.py now checks a copied macro after async refresh. tests/test_niri_hub.py drains callbacks in main-loop order after finding a mock race. Weston 332/332 passed. Syntax, diff, cancellation, VI/EN, configuration and privacy checked. No new dependencies. Media 174.1 MiB, OCR 60.5 MiB, 7 offline Chat probes per simulated five minutes.
- [x] 8.1 Vault persistence, durability and revision ordering. core/clipboard_vault.py and ui/vault.py serialize ordered updates outside GTK, retry and flush on exit. 14 focused tests passed including failure recovery, 0600, burst and restart. Three full Vault trials still spend 46.485 ms p95 at maximum size on the original bridge.
- [x] 8.2 Incremental previews, ID retrieval, full search and latency measurements. ui/vault.py, ui/window.py and WebKit Vault send preview deltas only while visible. Full-text background search and ID-based operations verified. 56 tests passed, one display test skipped. Full benchmark p95 0.066–2.405 ms, three reloads per size.
- [x] 8.3 Coalesce configuration writes and flush safely. core/config.py skips unchanged saves across controller calls under a single lock. Existing 400 ms debounce and final live-state flush retained. tests/test_core.py verifies 100 duplicates, nested edits and permission repair. 115 passed, one display test skipped.
- [x] 9.1 Reduce bridge, Chat rule, Studio and hidden DOM work. ui/window.py batches previews. ui/web/app.js reuses rule nodes and preserves selection on reorder. Studio skips unchanged badges. scripts/check_ui.py --scale-test verified 200 rules and 500 cards on WebKit. Weston 125/125 and Node Studio history passed.
- [x] 9.2 Check Drop streaming, caches, SSE and Drive queue teardown. core/local_drop.py shares frames after authorization and caches LAN discovery for five seconds. ui/drop.py no longer logs synced content. 66 tests and Node Drop rendering passed. Existing Drive queue verified with one mock browser, three page closures and retry/cancel coverage.
- [x] A5 Storage, IPC and frontend audit. Reviewed 951b5f6..d5a3384, 15 files. Weston 337/337, JS and Python syntax, Node rendering, permissions, failed writes, restart, hidden state, VI/EN, SSE revocation, cancellation and mocked browser teardown passed. Worst Vault p95 2.405 ms. No new runtime dependencies. Live Drive excluded.
- [x] 10.1 Apply Eco, Balanced and Performance policies with compatible defaults. core/config.py, ui/bridge.py and launcher load validated policies before GTK. ui/window.py applies workers, cache and scheduling live. tests/test_profiles.py covers twelve combinations, restart, invalid settings and environment priority. Weston 127/127.
- [x] 10.2 Bilingual accessible controls, restart guidance, reset and persistence. ui/web settings, i18n, CSS and scripts/check_ui.py --profile-check cover real VI/EN controls, reset, motion and two launcher sessions. Fixed clipped popover and contrast after native inspection. Weston 53/53. Eco restored Cairo + NEVER and two workers.
- [x] 11.1 Mixed workflows, pressure, cancellation, retry and shutdown stress. tests/test_rules_drive.py mixed fixture ran all nine tool paths with fake endpoints, 50 policy changes, 500 Vault entries and byte-checked upload. 11 focused tests passed. Full heavy stress ran 10 loops per imaging tool, 20 server lifetimes and reaped 40 children. No active reservations remained.
- [x] 11.2 Run 500 switches, 20 cycles and 30 minutes idle, analyze retained resources. Eco completed all 500 switches, 30 idle minutes, 20 restored views and 60 WebKit exit checks. Nine focused tests passed. See PERFORMANCE.md for the PSS step.
- [x] A6 Profiles and stress audit. Reviewed 51b0291..6d4e596 including resource locks, timer replacement, process cleanup, stop/cancel paths, validated old settings, isolated fixtures and VI/EN controls. No new runtime dependencies. Compared sleep plateau and stable descriptors. Weston 340/340 plus 11 launcher snapshots, scheduled worker, shutdown and session restore passed. Python, JS and whitespace checks clean.
- [x] 12.1 Inspect nine tools, themes, glass modes, widths, scale and profiles. Checked nine tools at 480/620/800/1024/1220/1440/1920 logical px, Weston scale 1 and 2. 126 native snapshots with DOM checks, rotating live policies and languages. Inspected representative layouts and 10 theme/glass captures. Seatless snapshot harness finishes viewIn explicitly. 48 focused tests passed.
- [x] 12.2 Exercise keyboard, pointer, dialogs, motion, localization and accessibility. scripts/check_ui.py --actions exercised Ctrl+1..9/L/K, filter, palette ARIA and focus, modal cancel, VI/EN, rule drag/drop handlers, Drive loading lock, toast expiry and Eco motion. Four snapshots inspected, three Node scripts passed. Synthetic DOM only. Physical hover, OS drops and screen reader remain manual.
- [x] 13.1 Repeat controlled comparisons against original and investigate gaps. scripts/compare_profiles.py completed 20 UI and 48 job trials against archived 637169e. Image and OCR digests matched and all Vault histories reloaded. Eco met five PSS targets. Documented timing, CPU, serialization and renderer tradeoffs. Six focused tests passed.
- [x] 13.2 Publish measurements, installation, profiles, limitations and rollback. README.md covers upgrade, rollback, profile choices, render troubleshooting and optional measurement tools. PERFORMANCE.md includes paired results and native UI commands. Verified bash syntax and installation including wrapper --help in a disposable HOME.
- [x] A7 Final UI, evidence, regression and synchronization audit. Reviewed 7fc9144..fdad525 and full baseline whitespace, all 68 paired trials, resource ownership, cancellation, private fixture and child lifetimes, UI, VI/EN, compatible settings and dependencies. Weston 340 passed, zero failed or skipped in 27.638 s. Three standalone Node scripts, Python compilation and JS syntax passed. Manual qualifications remain before production. No merge.
