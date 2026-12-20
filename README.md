# tiamos

Your CLI agents, at a glance: floating teammates with activity, experience, and gentle notifications.

**tiamos** means **team OS**: visible desktop teammates for your local coding agents.

Formerly **Agentlings** and **Codex Float**. Use `tiamos`; `agentlings` and `codex-float` remain compatibility aliases. Existing installations reuse their original state folder and singleton lock, preserving positions, themes, history, sounds and CLI registrations. Fresh installations use `tiamos` on every platform. Environment precedence is `TIAMOS_*`, then `AGENTLINGS_*`, then `CODEX_FLOAT_*`. Repository: [scanalesespinoza/tiamos](https://github.com/scanalesespinoza/tiamos).

For live-session compatibility, the GNOME extension UUID (`agentlings@agentlings.local`), D-Bus interfaces, Kitty socket and optional `agentlings-observer@` service retain their existing internal identifiers. Their visible branding is tiamos. These stable interfaces let an already running desktop and observer continue working during the rename. The Linux installer migrates the generated launchers and desktop/autostart entries, preserves unrelated files, and points Kitty's generated include at `tiamos.conf`.

**Windows, Linux, and macOS release packages:** see [RELEASES.md](RELEASES.md) for downloads, installation, architecture requirements, and the feature matrix. Linux now has optional [GNOME desktop integration](#linux-gnome-desktop-integration) for terminal focus, docking and global shortcuts. Other Linux desktops and macOS retain portable behavior. The Windows-specific workflow below continues to apply to the full Windows integration.

## Linux GNOME desktop integration

The source installation supports GNOME on Wayland (with XWayland for Tk) and X11 through a small Shell extension. It adds terminal activation/restoration, focus-dependent avatar sizing, docking to terminal geometry, monitor work areas and global shortcuts. Exact tab selection is available for GNOME Terminal through its accessibility metadata; terminal contents are never read. Other recognized terminals can be associated manually at the window level.

On Fedora, install dependencies and then run the installer **as your desktop user**:

```sh
sudo dnf install python3-tkinter python3-pillow-tk python3-psutil python3-gobject python3-pyatspi gnome-terminal
python3 scripts/install_linux.py --gnome-extension --autostart
tiamos on
```

The installer copies the source application to `~/.local/share/tiamos/app`, adds `~/.local/bin/tiamos` and a desktop launcher, and preserves the existing runtime preferences. `--autostart` is optional. The extension is installed under `~/.local/share/gnome-shell/extensions/agentlings@agentlings.local`; existing enabled extensions are preserved. **Log out and back in once after first installing the extension.** New extension code loads at the next desktop login; the shortcut update from an already running v1 extension has the live-session compatibility path described below. The installer does not end your desktop session or enable Shell unsafe mode. Run `tiamos off` before updating an existing installation.

With the extension available, `tiamos status` reports `capabilities.desktop_mode: "gnome"` and actual registered shortcuts. **Ctrl+Alt+Page Down** advances through **top → left → bottom → right → top**; **Ctrl+Alt+Page Up** reverses that cycle. These are **AvPág** and **RePág** on Spanish keyboards. The bottom group is centered above the work-area edge and wraps upward. Both menus expose all four positions and the cycle actions. A placement action regroups manually moved or docked avatars, and the selected position persists across app restarts. Arrow shortcuts are no longer reserved on Linux. **Ctrl+Alt+Enter** hides or shows every floating avatar, and **Ctrl+Alt+F** opens or closes the [agent observatory](#agent-observatory).

Version 3 of the extension reserves exactly these four shortcuts, with no modifier fallback, in three independent groups: the placement pair, visibility, and the observatory. An occupied key disables only its own group. The app reports which keys are busy, keeps every action in the menus, and retries every three seconds until the missing keys become available. Existing desktop bindings are preserved; transient login or cleanup conflicts recover without restarting tiamos. Updating from the already loaded version 1 works immediately without logging out: tiamos releases its old arrow grabs and temporarily uses two named GNOME custom shortcuts that deliver placement-only D-Bus signals. Unrelated bindings are preserved. Normal shutdown removes these compatibility bindings; startup cleans up any left by a crashed monitor. At the next desktop login, the current extension provides native grabs with the existing automatic crash cleanup. Updating from an already loaded version 2 also works without logging out: v2 keeps grabbing the placement keys natively, and tiamos adds two named custom shortcuts for **Ctrl+Alt+Enter** and **Ctrl+Alt+F** until extension v3 loads at the next login. No desktop restart or Shell unsafe mode is used for this migration.

Automatic tab association requires one unique exact tab title and a validated terminal-process ancestor, or a single terminal window with one tab and one CLI client. Multiple candidates remain unbound. For an ambiguous session, right-click its avatar, choose the existing manual binding action, and select its terminal tab within eight seconds. That binding remembers the selected GNOME Terminal tab, so double-clicking the avatar restores the same tab. Closed or replaced tab identities are rejected. Window IDs, process identity and current tab selection are checked before focus; a live CLI is never duplicated just because its window cannot be identified.

Without the extension or optional Python desktop dependencies, tiamos continues in `portable-beta` mode and reports the missing integration. Native Wayland integration on KDE/wlroots and exact tabs in terminals other than GNOME Terminal are not implemented. Fractional scaling and mixed-scale monitors still require validation; the local walkthrough covered GNOME 50 at 100% scale. Binary release packages remain portable unless built with the optional system desktop modules; the source installation above is the validated integration path.

To disable just the integration:

```sh
gnome-extensions disable agentlings@agentlings.local
```

The regression suite and real desktop walkthrough can be run locally:

```sh
python3 -m unittest discover -s . -p 'test_*.py' -q
# Additional Fedora test prerequisite:
sudo dnf install dbus-daemon
python3 scripts/smoke_linux_desktop.py
# Previous-extension shortcut migration, with private D-Bus and in-memory settings:
python3 scripts/smoke_legacy_shortcuts.py
# Live placement keys and persistence (moves avatars and restarts only tiamos):
python3 scripts/check_live_placement.py
# Kitty watcher and focus integration (temporary test terminal):
python3 scripts/smoke_kitty.py
# Real avatar double-clicks; requires running monitor and at least two bound Kitty sessions:
python3 scripts/check_live_kitty.py
```

The walkthrough creates a private D-Bus session, GNOME compositor and virtual monitor. It selects two real GNOME Terminal tabs, tests focus sizing, minimization/restoration, double-click docking, following changed window geometry, both complete placement cycles, bottom alignment, recovery after a real shortcut conflict, and shortcut cleanup. Sessions and input are synthetic; no agent or model is launched, and the operator's desktop settings and input are untouched. The original portable smoke test remains available as `scripts/smoke_release.py`.

### Agents running through sudo or su

Ordinary discovery observes the desktop user's CLI processes. A CLI running as root in that user's terminal would otherwise be missing from the avatars. An optional metadata observer can show these existing processes without restarting them or running the graphical application as root:

```sh
# Run from the desktop user's shell, after installing the application:
sudo python3 scripts/install_observer.py --uid "$(id -u)"
tiamos off
tiamos on
```

Linux discovery reads each process's current controlling-terminal identity, so tabs opened after the monitor or observer starts are discovered without a restart.

The installer copies a root-owned observer and enables `agentlings-observer@<desktop-uid>.service`. It accepts only live elevated CLI processes descended from that user's terminal. Background servers and other users' processes are excluded. A CLI client suspended in its shell (Ctrl+Z) or a zombie is hidden only when a live client of the same provider shares its terminal, both here and in normal discovery: Claude Code reports the suspended client and the one started next in that tab as the same session, which would otherwise appear twice. A lone suspended session stays visible; debugger stops (Linux `tracing-stop`) are never treated as suspended. Without activity access, companions show **Admin 1**, **Admin 2**, etc., with an explicitly unknown state.

For Codex clients running as root, opt into sanitized local activity and Kitty pane focus:

```sh
# Run as the desktop user:
python3 scripts/install_linux.py --autostart --kitty
sudo python3 scripts/install_observer.py --uid "$(id -u)" --activity
```

The activity option grants the root-owned observer read-only access to `/root/.codex` inside its service sandbox. For shared-server Codex clients, it correlates the latest substantial assistant text logged by each process with exactly one conversation. It then uses the normal incremental lifecycle reader for titles, activity, completion, XP and statistics. Matching is bounded and version-dependent; absent, ambiguous or insufficient recent evidence stays unknown. It never guesses a chat from its working directory. Raw transcripts, terminal text, environment, arguments and credentials are not exported. The desktop GUI stays unprivileged. Elevated Claude sessions currently retain metadata-only discovery.

The Kitty installer adds a separate config include, a watcher and `Ctrl+Alt+Shift+F12` to start the private bridge. New Kitty windows start it automatically. For an already open Kitty instance, reload its config and press that shortcut once. The bridge receives Kitty's private control FD and exposes only filtered pane identities and focus of an existing pane through a socket restricted to the desktop user. It does not enable general remote control or expose terminal input/output. Exact shell ancestry connects each avatar to its pane; double-click selects it without launching another CLI. This adapter currently requires one Kitty instance with one native window; multiple tabs and split panes are supported, while ambiguous native windows remain unbound.

Set `TIAMOS_DISABLE_ELEVATED_OBSERVER=1` to exclude elevated sessions from a monitor (also used to isolate synthetic desktop tests).

Snapshots under `/run/agentlings-observer-<uid>` are root-owned, group-readable, atomically replaced and expire after eight seconds. The consumer rejects writable, redirected, oversized or expired files. `tiamos status` reports observer health separately. Disable it with `sudo systemctl disable --now agentlings-observer@$(id -u).service` from the desktop user's shell.

Run native Codex and Claude Code CLI sessions in Windows Terminal with draggable animated companions. The ChatGPT/Codex desktop app can remain closed. Codex companions have a dark blue background; Claude companions have a dark orange background. Each companion has a persistent color and accessory, with gestures for observed activity; an idle session sleeps. Only native CLI sessions or sessions launched through this utility with activity today are shown, using the Windows local date.

## Install

Requires Windows, Python 3.12 with Tkinter, Pillow, and Codex CLI and/or Claude Code CLI. Automatic discovery of existing sessions uses Windows Terminal. Managed Codex launches also support a standalone console fallback.

```powershell
npm install -g @openai/codex
codex login
python -m pip install -r requirements.txt
.\install.ps1
```

The installer writes `tiamos.cmd` into the user's `bin` directory. Keep that directory on PATH. The separately installed npm CLI is preferred. Model, permissions, configuration, and existing hooks are preserved. Normal Codex folder/hook trust prompts still apply; this utility installs no hooks.

## Daily use

```powershell
tiamos new D:\git\my-project
tiamos list
tiamos resume <session-UUID>
tiamos on
tiamos off
tiamos toggle
tiamos status
```

`new` creates a persistent, named conversation through a short-lived local Codex app-server connection, then opens `codex resume <id>` in its own terminal. Creating the conversation does not submit a prompt or model turn. `resume` opens an existing conversation; if its managed terminal is already alive it activates that window instead. A per-session OS lock prevents concurrent managed CLI owners. Launching a session automatically starts the avatars when necessary. `off` stops only the avatars; terminals and agents keep running.

Each managed terminal has a unique fixed title and a dedicated window. Existing native CLI clients in Windows Terminal are also discovered automatically, including resumed chats whose saved source still says `vscode`. Each tab receives its own avatar and native tab identifier. Double-click selects the exact tab; changing tabs exchanges the full-size avatar even when both tabs share one window.

- Double-click an avatar to restore its terminal. If its managed CLI has exited, double-click resumes the conversation in a new terminal.
- The foreground CLI session's avatar is 178x152 pixels; others are 89x76 pixels. When no supported CLI terminal/tab is active, all avatars return to 178x152 pixels. Switching to another application, minimizing or closing the terminal, or selecting a non-CLI tab clears the highlighted session. Returning to a CLI tab restores the size distinction automatically.
- Closing all terminals keeps today's previously detected companions available at the same normal size. Double-click reopens the corresponding conversation. Sessions from earlier days are excluded.
- The selected avatar follows the upper-right client area below the title-bar controls. Avatars stay visible when their terminal is minimized, keeping their last on-screen position and showing a gray border. Double-click restores the terminal; the selected avatar resumes docking after restoration. Avatars also remain available on the desktop after the terminal closes.
- Dragging a selected avatar undocks it until reselection. Positions persist across avatar restarts.
- Right-click for terminal activation, manual binding, or **Apagar todos**.

Opening a context menu hides the hover card and suspends automatic hover details across all avatars until the menu and its submenus close. Normal hover resumes after dismissal. Explicit detail/profile menu actions still open the requested card.

## Colors and live refresh

Provider colors are stored in `%LOCALAPPDATA%\tiamos\themes.json`. Background defaults are dark blue `#24364b` for Codex and dark orange `#493326` for Claude. Text and notice colors automatically adapt to the background unless explicitly overridden. Quote hex colors in PowerShell so `#` is not interpreted as a comment.

```powershell
tiamos theme codex --background "#24364b"
tiamos theme claude --background "#493326"
tiamos theme codex --foreground "#f1f5f9" --notice "#ffd18a"
tiamos theme codex --foreground auto --notice auto
tiamos theme edit
tiamos refresh
tiamos theme show
tiamos theme reset
```

`theme edit` opens the JSON file in Notepad. Right-click any avatar for **Editar colores globales** or **Recargar colores**. Saved changes reload automatically in about one second, including sprites at both sizes, text, and unread badges. No avatar or CLI restart is needed, and placement, selection, visibility, and personality remain intact. `refresh` validates the file and confirms the running app has applied the palette; when avatars are off, it prepares colors for the next start. `theme reset` restores dark defaults for both providers.

The JSON accepts `codex` and `claude` objects, each with optional `background`, `foreground`, and `notice` colors in `#RRGGBB` format. Omit `foreground` and `notice` to use automatic contrast. Missing provider settings use defaults. Invalid JSON, unknown keys, and invalid colors keep the last valid live palette; `tiamos status` reports `theme_error`. Fix and save the file to recover automatically. A cold start with an invalid file uses dark defaults. Custom colors are local preferences and are not committed to Git.

## Group menu and previous sessions

A 36-pixel circular **⋮** button follows the end of the automatic avatar group, including wrapped rows/columns. For a fully manual group it stays near the last companion, avoiding overlap where space permits. It remains available when avatars are hidden or there are no sessions. The button is a control, not an extra session.

Its border is mint while any session is working, amber when a working session explicitly requests intervention or its latest tool action failed, and gray otherwise. Tool waits alone do not request attention; unavailable sessions do not contribute stale alerts. The menu shows working/resting/unknown counts and visible/total avatars, including hidden sessions in activity counts. These observations reuse the existing one-second refresh; the button and avatar sizes are unchanged.

- **Ocultar avatares / Mostrar avatares** toggles the whole group. Ctrl+Alt+Enter uses the same state; the circle stays visible to restore the group.
- **Observatorio de agentes** opens the full-screen [agent observatory](#agent-observatory) (Ctrl+Alt+F where registered).
- **Avatares visibles** chooses individual companions. These choices persist across restarts and are preserved while the whole group is hidden.
- **Mostrar todos los avatares** restores every currently listed companion, clearing their individual hidden choices and the temporary group hide.
- **Ubicación**, **Modo tranquilo**, **Sonidos**, and **Apagar tiamos** remain reachable from the group menu even when no avatars are visible. Placement shows the registered shortcuts where supported.
- **Sesiones anteriores…** opens a searchable list of available local sessions with date, provider, and title. Select a row and choose **Mostrar avatar** (or double-click the row). This adds its avatar without opening or resuming a CLI. Double-click the avatar separately to activate/resume its terminal using the existing live-client safeguards.
- **Volver a sesiones de hoy** removes explicit historical additions; today's sessions remain. Historical additions persist across restarts until cleared.

The history picker focuses search when opened. Use Down to select a result, Enter to show its avatar, and Escape to close. Filtering preserves a selection that still matches. Loading, no history, and no search matches have separate messages; read warnings remain visible while filtering. Showing an avatar is disabled during loading and requires a valid selection; sessions already added are excluded.

The history list is loaded only on request, in a short-lived background worker, with no recurring history scan. It reads up to 200 unarchived top-level Codex metadata rows and up to 200 recent main-session Claude files, inspecting at most 5,000 file entries per configuration root and only the first/last 64 KiB of each selected file. It excludes missing Codex logs, Claude records without usable session/workspace metadata, nested subagents, and ambiguous Claude UUIDs across roots. It does not retain conversation prose, tool output, or commands. Some Claude titles or records outside those bounded metadata samples may be unavailable. Already shown sessions are managed from **Avatares visibles** rather than duplicated in history. Visibility selections live in `visibility.json`; explicit historical identities/workspaces live in `shown-history.json`, both under the local runtime directory.

## Observed session states

The caption, details, group summary, inbox and input sounds share the same interpretation of explicit session evidence. A request for your response uses a speech bubble, a tool wait uses an hourglass, an interrupted turn uses a pause symbol, and unavailable activity uses a question mark. Completed turns say **Turno terminado**; completion does not certify the result or its validation. Compact companions use shorter versions of these labels.

tiamos never infers a need for human input from elapsed time. Missing or stale data does not become completion, interruption or a new request. A known closed terminal remains **CLI cerrado** and can be resumed. The `companions` section in `tiamos status` includes the interpreted `status` alongside the displayed sprite.

The activity card also shows the last observed test/build check, its reported outcome and age, and whether file edits were observed afterward. A tool's reported success does not establish test coverage or certify the current workspace. Unknown outcomes remain unknown. These summaries use the existing fixed activity categories, retain only one check and one edit in memory, and reconstruct from the existing session reader without storing commands or output or launching any checks. Equal timestamps preserve observed event order. The CLI exposes this metadata under `activity.<session>.verification`.


### Delegated work (Claude subagents and background tasks)

Claude often hands work to background subagents, background shell commands, monitors or workflows, ends its own turn, and waits for their completion notices. Previously such a session looked finished or silent. tiamos now follows those tasks from the transcript: every background launch and its identifier, resumes through `SendMessage`, `TaskStop`, and the `<task-notification>` completion notices. Notices are read whether they are queued, delivered while Claude works, or delivered as a message. A batch of notices in one message is handled too.

While delegated work runs, the companion shows **Trabajando con subagentes** (for example **3 tareas en curso**) instead of a finished turn. It stays in the active group, and the completion sound and the new-result notice wait until the delegated work and the follow-up turn end. The detail card and observatory list the running tasks with their short descriptions and latest activity. Each subagent's own transcript counts as a sign of life, so a long delegation is not reported as "sin señales". A task without a completion notice stops counting after a period of silence: 30 minutes for a subagent, the monitor's own timeout, or 6 hours for commands and workflows. Only task identifiers, kinds, short sanitized descriptions and times are kept. This applies to sessions run with sudo as well, through the elevated observer; reinstall it with `sudo python3 scripts/install_observer.py --uid "$(id -u)" --activity` to update.
## Attention inbox

Open **⋮ → Necesita tu atención…** to review explicit requests for input, observed tool errors, interrupted turns, and unread results in one list. The group ring remains amber while notices are pending, including hidden companions. Enter opens the selected available session; **Marcar visto** or Ctrl+Enter acknowledges an error, interruption, or result. Escape closes the inbox. Requests for input must be answered in their original terminal and cannot be dismissed as resolved here. An ordinary tool wait never becomes a request for human input.

With many notices, type in **Buscar** to find a session or reason (case and accents are ignored, and every word must match), and choose a notice type (input, tool error, interruption, result). The counter shows filtered and total notices (**2 de 7 avisos**), and an empty filter result says how many are still pending. **Ctrl+F** focuses the search, **↓** or **Enter** moves to the list, **↑** on the first row returns to the search, and **Esc** (from anywhere in the inbox) first removes the search and the type filter, then closes. Every opening starts unfiltered, so an old search never hides new notices. Filtering works on the rows already read, so it never reads sessions again. The selection stays on the same notice while that notice remains visible, including when new notices arrive; if a filter hides it, the first match is selected. Hover cards are suppressed while the inbox is open, so they never cover it.

Errors and interruptions observed after initial discovery remain until acknowledged, even after recovery or a monitor restart. First discovery establishes a baseline for historical errors and interruptions. The latest event of each kind is retained for up to 128 sessions; timestamps and acknowledgment watermarks are saved in `attention.json`, without titles, commands, paths, or conversation text. Result notices use the existing acknowledgment behavior and are listed for currently shown sessions. Unavailable sessions are marked as stale and cannot be opened from an old inbox row.

The inbox creates its window only when opened, reuses the existing update loop, and does no rendering while hidden. It adds no transcript scan, background worker, polling timer, or dependency. A tool error is an observed event, not a declaration that the whole task failed; a completed turn still needs human review.

Avatar painting applies only changed widget properties. Hidden companions keep observing their sessions and recording notices, but skip animation generation and painting. Quiet mode keeps a still frame without repeatedly resending it to Tk. Native window observations are shared only within one UI tick; opening a session always validates its window afresh.

To compare desktop overhead locally, run `python scripts/benchmark_desktop.py --sessions 6 --seconds 10`, then repeat with `--quiet` and `--hidden`. The benchmark uses temporary synthetic sessions and its own isolated monitor. It reports CPU as a percentage of one core and peak sampled resident memory after warmup; use matching settings on the same machine. It does not scan operator sessions or apply a hardware-dependent CI threshold.

## Starred companions

Right-click an avatar and open **Starred → Destacar avatar** to mark it with a star. Choose **Estrella**, **Círculo**, **Rombo**, **Triángulo**, **Cuadrado**, or **Hexágono** in that submenu to change the marker; choosing a symbol also enables it. Uncheck **Destacar avatar** to remove the marker while remembering the selected symbol. Choices are per session for both Codex and Claude and persist in `starred.json` under the runtime state directory.

The small amber shape sits **left of a right-side stack**, **below a top stack**, or **right of a left-side stack**. Dragged or terminal-docked companions use the current group placement direction. It follows movement and full/half size, hides with its avatar, and stays visible when the associated terminal is minimized. Automatic wrapping reserves marker space without covering neighboring companions, levels, or status text. Avatar content remains 178×152 / 89×76; markers are 18 / 14 pixels with a four-pixel gap. On Linux/macOS the marker has a small background matching its avatar.

The marker itself accepts right-click for the same session menu and double-click for terminal activation. These are personal visual labels, not scores or unread-result indicators. Shapes use native canvas geometry with one small window only for each marked avatar, reuse the existing UI tick, and add no process, dependency, or polling timer. Removing a marker releases its window; hidden marked sessions retain the preference.

## Session levels and a compact team profile

Each avatar displays its session level (`N1`, `N2`, etc.) in the existing title and a two-pixel XP progress bar. Avatar dimensions remain 178×152 / 89×76; there is no additional desktop window or animation. Hover and choose **Perfil · XP**, or right-click **Perfil · nivel y estadísticas**, to replace the activity card with a compact profile. Clicking **Perfil · XP** pins the card so resizing or moving the pointer cannot dismiss it. **Actividad** switches back and keeps it pinned; use **×** to close or **Fijada** to restore hover dismissal. Opening only the profile does not acknowledge an unread work result.

The profile separates **today** (Windows local date) from **available session history**. It shows XP, actions, successful/error/unknown tool outcomes, completed and interrupted turns, today's successful validations/builds, edit actions, waits, API errors, and average completed-turn duration. The tool success percentage includes only known successful/failed non-wait tool results, with the numerator and denominator visible. Unknown outcomes stay separate. A validation count is a classified tool action, not a number of individual test cases; an edit is a tool action, not a file or line count. Duration includes waits and is not CPU time. Missing turn boundaries cannot be counted as completed work.

The profile opens in a compact **Gráfica** view. Its line shows accumulated XP at the last seven explicitly closed turns, with amber points for interrupted turns; ongoing-turn XP remains visible in the level header. A single closed turn is a point rather than an invented trend. The vertical axis fits the visible XP range, so slope is not a cross-session comparison. The adjacent outcome trend compares the last three closed turns with the previous three, in percentage points (pp), showing both sample sizes. It requires six closed turns and at least five known tool outcomes in each group; otherwise it reports insufficient data. This is a descriptive change, not proof of skill improvement or statistical significance.

Five horizontal bars show observed tool success rates for validation/builds, editing, exploration, delivery/Git, and other tools. Unknown outcomes are excluded from the denominator. The star marks the highest rate among areas with at least five known results, including ties, and never marks a zero rate. Counts remain visible so a tiny sample is not mistaken for demonstrated expertise. **Cifras** switches to the numeric profile, and **Gráfica** returns; both stay pinned and reuse the same card. Avatar dimensions are unchanged. Charts use a fixed native Tk canvas, keep only seven turn summaries and five numeric area buckets, and redraw only when chart data or the accent changes. No plotting library, extra process, transcript scan, or animation timer is added.

XP is deterministic and shared by both providers:

| Observed event | XP |
| --- | --- |
| Successful tool action | +2 |
| Action with no explicit outcome | +1 |
| Successful validation/build | +3 additional |
| Explicitly completed turn | +10 |
| Failed action, API error, waiting, or interrupted turn | No bonus |

Action XP is capped at 50 per turn; completion adds up to 10 more. Actions without an observed active turn earn no XP and are excluded from this profile. Previously earned action XP is retained when a turn is interrupted. Level L starts at `50 × L × (L − 1)` total XP: level 2 at 100 XP, level 3 at 300, level 4 at 600. There are no rankings, penalties, or notifications. Volume and tool outcomes are signals for understanding activity, not certification of task quality, correctness, or business impact.

Counters reuse the existing incremental transcript readers. There is no second scan, polling loop, model call, database, or new background process. Memory holds numeric lifetime aggregates plus at most eight local day buckets and bounded recent turn IDs. Restarting rebuilds the same aggregates from the available session transcript; repeated polls do not add the same events again. If logs are removed, truncated, compacted, or unavailable, levels describe the remaining readable history rather than an independent permanent score. Resuming the same session retains the level as long as its history remains available; a new session starts separately. Provider log formats and event coverage can differ, so raw totals are not a fair leaderboard between agents. `tiamos status` includes numeric `statistics`, without commands, tool output, objectives, or result prose.

## Understand each session

Claude sessions already running in Windows Terminal are discovered without restarting them or installing hooks. The adapter validates the interactive session's PID and Windows process creation time against Claude's local session registry, and reads its reported state. Conversation titles, including automatic title changes, help associate the exact tab. Namespaced identities keep Codex and Claude separate even in the same workspace. Ambiguous tab matches remain unassigned rather than selecting another session. Windows Terminal title overrides or older Claude versions without the local session registry can prevent automatic binding.

The adapter reads top-level Claude JSONL records incrementally for bounded objective/progress/result previews and fixed tool categories. Subagent records, API request payloads, reasoning, and tool output are not retained. Recognized idle/working metadata determines liveness; unsupported states without lifecycle evidence show **Sin estado**. API failures and interrupted turns do not produce a success celebration. Claude's local formats are version-specific.

Both providers share dragging, focus sizing, docking, hide/show, detail cards, quiet mode, and personalization. Today's closed Claude sessions remain available; double-click resumes them with `claude --resume <session-id>` in their original workspace. The existing `new`, `list`, and `resume` launcher commands remain Codex commands. Claude authentication, Vertex settings, and hooks are left unchanged.

Each session keeps its own color and accessory across restarts. Companions read a book while exploring, type or hold a pencil while editing, show moving test lights during validation, and hold a wrench after an observed tool error. These gestures describe activity categories, not the agent's thoughts or proof that a task succeeded. A short wave acknowledges explicit terminal selection; dragging produces a small reaction inside the avatar without moving the window by itself.

Companions have softly shaded shells, inset glass faces, subtle highlights, and smooth contours at both sizes. Brief blinks accompany active gestures; resting, waiting, and carried companions have distinct expressions. Artwork is drawn locally and cached, preserving custom backgrounds, the existing animation cadence, and quiet mode's still, open-eyed active face.

An explicit wait on a tool shows an hourglass and **Esperando**. The session remains working; this does not imply that it needs user input or has stalled. Ordinary silence alone never triggers a waiting or error claim.

Right-click and choose **Personalizar compañero** to select one of eight colors and four accessories for that session. Changes apply immediately at both sizes and persist across restarts. **Restablecer aspecto automático** returns to an automatically assigned available combination. Automatic assignment avoids occupied combinations while space remains; deliberate custom choices may match another session.

A newly completed turn gets a three-second celebration and an amber **new result** dot. The dot remains until you open that session's detail card or successfully activate its terminal, including across avatar restarts. A new working turn does not erase an unread prior result. Interrupted turns do not celebrate or create a result notice; neither do startup history or turns whose latest tool reported an error celebrate. A normal completed turn may still require follow-up: the celebration marks the end of the turn, not independently verified success.

Right-click any avatar and enable **Modo tranquilo** to freeze animations and suppress waves/confetti and notification sounds for all companions. Colors, activity captions, result dots, hover cards, dragging, and terminal selection remain available. The setting persists across restarts. There is no autonomous desktop movement.

### Notification sounds

Open **⋮ → Sonidos**, or right-click any avatar and choose **Sonidos**, to enable/disable audio, select **Volumen** (0, 10, 25, 50, 75, or 100%), or choose **Probar sonido**. Sounds start enabled at 25%. Settings persist in `sounds.json`; they control only this application's audio, not Windows volume. Quiet mode temporarily suppresses sounds without changing that preference. Hiding avatars does not mute their notifications.

Four brief, soft synthesized chimes distinguish a newly completed turn, an observed tool/API error, an explicit request for intervention, and a level increase. Completion is an observed lifecycle event, not a certification that the work is correct. Interrupted turns and completions whose last tool failed do not play the completion chime. Intervention is announced only when the provider exposes the explicit **Esperando intervención** state (currently Claude); ordinary tool waits and inactivity do not imply a request for help.

Startup, first discovery of a session, and historical records are silent. Only subsequent fresh events notify. Simultaneous events produce one chime, prioritizing intervention, error, level, then completion. Automatic playback is limited to one chime per three seconds, with repeated errors limited to one per session per twenty seconds. Suppressed events are not queued or replayed after unmuting. **Modo tranquilo** also disables the preview until it is turned off.

Playback uses Windows asynchronous audio and short local WAV files generated on demand (at most four files, under 120 KB total). It adds no audio dependency, worker process, or polling timer. `tiamos status` exposes the sound preference, volume, quiet suppression, and any playback error; an unavailable audio device does not stop the avatars.

Hover over an avatar for a compact detail card without moving keyboard focus away from the terminal. The card shows the project, current objective, working/resting state, turn duration, latest observed activity, and up to three recent tool outcomes. The floating caption summarizes the current observed phase, such as editing, validation, or investigation.

The latest assistant progress message appears while the turn is working; the latest reported result appears after completion. These are excerpts of what the session communicated, not an independently verified completion claim or a progress percentage. A check mark means a tool reported successful completion or exit code zero; an exclamation mark means it reported failure. If the latest tool failed, an amber message explains that outcome while preserving the session's working state. A later successful action clears the message; earlier errors remain in the recent history until newer actions replace them. Empty optional sections are hidden.

When a new turn begins, the card also retains the previous completed turn's reported result in a separate section. This makes an unread prior result available alongside current progress. If that turn had no final message, the card says so instead of presenting progress as a final result. Only one bounded, sanitized prior result is retained, in memory; it is excluded from runtime state files.

Move the pointer into the card to read it, choose **Fijar** to keep it open, or close it with **×**. Right-click an avatar and choose **Ver detalles de la sesión** to open it pinned. **Ir a la terminal** selects that session's exact tab. Double-click and dragging keep their existing behavior. Only one detail card opens at a time.

If session updates become unavailable, the card explicitly marks its information as stale and freezes an active turn's observed duration at the last successful update. Historical actions and reported progress remain readable. Normal timing and state return automatically when reading recovers.

Objective and progress previews are bounded and sanitized locally, retained only in memory, and excluded from runtime status files. Common credential markers cause the whole preview to be omitted; paths, URLs, email addresses, and long opaque identifiers are redacted. Fenced code blocks and inline code are omitted from prose previews. Previews still contain ordinary session prose, so consider what is visible when sharing a screen. Tool commands, tool output, and reasoning content are never displayed in the card. `tiamos status` includes only fixed activity categories, timestamps, counters, and card state.

## Group placement and global shortcuts

**Active first, newest first.** The automatic group shows active companions (working, waiting for your answer or for a tool) first, then inactive ones, separated by a thin dashed divider. Within each group the most recent task or update comes first: a turn that started, finished or was interrupted, or a request for your answer. Tool actions alone do not reorder companions, so they keep their places while they work. The newest update blinks with a yellow border until you attend to it: hover for its details, open its terminal, focus its terminal, or click it in the observatory. Events from before tiamos started do not blink. Inactive companions show how long ago their turn ended, for example **Turno terminado · hace 12 min** (just **hace 12 min** on small companions). `tiamos status` reports `groups` and `spotlight`.

New companions default to a centered row at the top of the monitor, with spacing based on their actual size and additional rows when needed. Adding sessions or changing the active session reflows the automatic group. Dragging a companion removes it from automatic placement and preserves its position across restarts.

The application registers these global shortcuts only when Windows reports the entire group is available:

| Shortcut | Position |
| --- | --- |
| Ctrl+Alt+Up | Top center |
| Ctrl+Alt+Right | Right center |
| Ctrl+Alt+Left | Left center |
| Ctrl+Alt+Enter | Hide/show all avatars |
| Ctrl+Alt+F | Open/close the agent observatory |

**Ctrl+Alt+Enter** temporarily hides every avatar and the detail card; press it again to restore them. Sessions keep running, positions are retained, and newly discovered companions remain hidden until you restore the group. Placement shortcuts can still reposition the hidden group. Restarting the avatar application starts visible. **Ocultar avatares** and **Observatorio de agentes** are also available in the avatar context menu and the group menu.

Placement shortcuts reposition all companions on the monitor containing the mouse pointer, reset their manual placements, and keep the group centered and separated. The chosen group position persists. Group placement overrides terminal docking until the next explicit double-click, which can anchor the selected companion to its terminal again. Automatic focus changes preserve the chosen group placement.

If any preferred shortcut is already registered, the application releases partial reservations and tries Ctrl+Alt+Shift with the same arrows. `tiamos status` reports the shortcuts actually registered and any registration error. The same three placements are always available from the avatar's context menu. Shortcuts are released when avatars are turned off.

Plain `codex` clients are matched using their live process workspaces and terminal footer metadata. The initial scan inspects inactive tabs once after at least two seconds without user input, then restores the originally selected tab. Later polls inspect the selected tab and reuse validated tab associations. The helper returns only workspace/title metadata and tab identifiers, without saving terminal transcripts or input. Ambiguous matches are left unassigned; the manual binding option remains available for other console hosts. Active unmanaged turns cannot be resumed into a second CLI.

Starting another CLI client or persisting/renaming a conversation automatically refreshes the tab inspection, even inside an existing terminal window. An inactive new tab is discovered after the next two-second input-idle interval; no avatar restart is required. Ordinary turn timestamp updates do not trigger additional inactive-tab inspections.

## Agent observatory

**Ctrl+Alt+F**, or **Observatorio de agentes** in either menu, opens a full-screen window that shows the whole team in much more graphic detail. Press **F11** to switch between full screen and a regular window, and **Esc** or **Ctrl+Alt+F** to close it. With several monitors, **Shift+←/→**, the number keys (**1**, **2**, …), the **Pantalla N de M** header button or the right-click menu move it to another monitor, in full screen or as a window. F11 enters full screen on the monitor where you left the window. The chosen monitor and mode are remembered across openings and restarts (`observatory.json` in the runtime directory). Monitors are numbered left to right. While it is open, the floating avatars and the group button step aside; they return when it closes.

- **Header:** team counts by condition (needing your intervention, with problems, results to review, working, resting, closed or without state) and the time.
- **Active and inactive sections:** the rooms are split into **Activos** and **Inactivos**, each ordered newest first, with cards newest first and their end time (**terminó hace 12 min**). The newest update blinks, is tagged **MÁS RECIENTE**, and always leads the attention strip, even when its card is further down.
- **Attention strip:** every session that needs you, with the reason: a session waiting for your answer, a failed latest tool action, an interrupted turn, a new result to review, or a working session without new signals for five minutes or more. That last observation reports elapsed silence, not a diagnosed stall.
- **Directories as rooms:** each working directory is drawn as a folder containing the avatars working in it. Its outline uses the most urgent member's color and pulses while someone needs your intervention. A stacked bar summarizes the accumulated activity areas (exploration, editing, validation, delivery, tools) of its sessions.
- **Agent cards:** the animated companion, provider and level, a status pill, current phase, turn duration, action count, time since the last signal, the latest tool actions with their outcome, and XP progress. Rooms switch to compact cards when space runs out; use the mouse wheel to reach rooms below.
- **Selected session:** the side panel shows the same evidence as the detail card (activity, latest actions, verification, objective, latest progress or result, alerts).
- **Session events:** a feed of the events derived from successive observations: turns started and finished, interruptions, tool actions and their errors, requests for your answer, tool waits, closed or reopened CLIs, and sessions entering or leaving observation.
- **Timeline:** the last 15 minutes per session, with the running turn as a bar and events as markers.
- **Filesystem map:** the window mode (F11) opens on a map of where the agents work; **M** or the header tabs switch between **Salas** and **Mapa de archivos** in either mode. The common root becomes a caption, and each working directory a branch with the directories, files, web hosts and MCP servers its agents read, searched, ran or edited. Paths outside every working directory appear under **Otras rutas**, and web hosts and MCP servers under **Web y MCP**. Colors show the dominant access (write, read, search, run) and fade with age. A red ring marks a resource whose tool reported an error; an amber lock marks names that suggest secrets (for example `.env` or `*.pem`). Each agent sits in the left column, linked to its directory, with dashed trails to its latest resources: one per agent, and four for the selected agent. Click a resource for its path, access counts, last access and the agents that touched it. Each working directory shows its 16 most recent resources (10 with four or more sessions), and the rest are counted as `+N`.

Click a card or attention item to select it; double-click to go to its terminal (the observatory closes first). Right-click offers **Ir a la terminal** and **Marcar avisos como vistos**. The observatory reuses the bounded summaries that already feed the avatars; it reads no terminal contents, and its event history is kept in memory only (up to 400 events). For the map, the session readers keep up to 240 resource identities per session in memory: paths, web hosts and MCP server names with access counts and times. They never keep file contents, command lines or URLs beyond the host. A command's argument counts as a path only if it exists relative to the command's working directory. These identities are not written to disk, and sessions shown through the elevated observer never send them across the privilege boundary. `tiamos status` reports `observatory.visible`, `fullscreen`, `view`, `monitor`/`monitors` and the selected session.

## Agent network (context-peer)

tiamos can show agents on other machines that coordinate through a [context-peer](https://github.com/os-santiago/context-peer) hub. The integration is optional and **read-only**. Without it, tiamos works unchanged.

- **Identity:** tiamos uses its own **observer** identity (role `observer`: it can read but never publish, and has no signing key). It never uses another agent's or the human's credentials.
- **Install:** ask the hub operator for a tiamos observer bundle and its SHA-256, then run as your desktop user:

  ```sh
  python3 scripts/install_context_peer.py --bundle tiamos.cpeer-bundle.tar --bundle-sha256 <hash> --delete-bundle
  tiamos off && tiamos on
  ```

  This creates a private virtual environment (`~/.local/share/tiamos/context-peer/venv`) with context-peer pinned to a reviewed commit. It installs the bundle into `~/.config/tiamos/context-peer/` (directory mode 700, credentials and key mode 600). tiamos's own Python never imports context-peer: a small helper (`context_peer_bridge.py`) runs in that environment and passes verified snapshots to tiamos as JSON lines.
- **Windows:** context-peer runs only inside WSL2 (it needs POSIX permissions to protect its credentials; see its [WSL2 guide](https://github.com/os-santiago/context-peer/blob/main/docs/wsl2.md)), so tiamos.exe reads the hub through WSL2. In a WSL2 distribution with Python 3.11+, as your Linux user:

  ```sh
  git clone https://github.com/scanalesespinoza/tiamos.git ~/tiamos
  install -m 600 /mnt/c/Users/YOU/Downloads/tiamos.cpeer-bundle.tar ~/ && rm /mnt/c/Users/YOU/Downloads/tiamos.cpeer-bundle.tar
  python3 ~/tiamos/scripts/install_context_peer.py --bundle ~/tiamos.cpeer-bundle.tar --bundle-sha256 <hash> --delete-bundle
  ```

  Keep the bundle and everything it installs under the Linux home, never under `/mnt/c`. Besides the client and the identity, the installer copies the reader into `~/.local/share/tiamos/context-peer/` and writes `%USERPROFILE%\.config\tiamos\context-peer\wsl.json` (the distribution name only, no secrets). With that marker, tiamos.exe starts the reader with `%SystemRoot%\System32\wsl.exe -d <distribution> --cd ~ --exec …` (no console window, no Windows variables forwarded) and shows the same views; without it, tiamos never starts WSL. Then restart tiamos on Windows. The hub sees the **Windows host's LAN IP**: the hub firewall must allow it (WSL2 guide, section 3). After Windows sleeps, a lagging WSL clock can break TLS (`sudo hwclock -s` or `wsl --shutdown`). Check out the tiamos version that matches tiamos.exe (`git -C ~/tiamos checkout <tag>`) so the reader and the app agree, and update later with `python3 ~/tiamos/scripts/install_context_peer.py --upgrade-client` after updating the checkout. Run the installer as the distribution's default user: `wsl.exe -d` starts the reader as that user. If tiamos shows *WSL: lector no disponible (código N)*, the distribution, the client or the reader is missing in WSL. The reader exits when tiamos closes its input, so no reader is left holding a hub connection. If the installer cannot reach Windows (interop disabled, drives not under `/mnt`), it prints the marker's path and content to create by hand.
- **What it reads:** only verified items. context-peer drops any message or document with a missing, invalid or unknown signature, and tiamos shows how many were dropped. It reads presence, message threads (both subject formats, through the library's own decoding), the latest handoff per project and decisions. The helper reads the stream by sequence and creates no consumers.
- **Observatory → Red de agentes** (or **M**):
  - **Participating agents:** remote agents and the human, with their state (working, waiting for review, blocked, idle). Without fresh presence, a verified message from the last 15 minutes shows the agent as **Activo por mensajes**. Each card shows the project, presence note and last verified message. Arcs show how many messages each pair exchanged in the last two hours.
  - **Computers:** this computer by hostname, with exact counts of running local Claude and Codex instances observed by tiamos (including elevated ones). One dot per instance: working (pulsing), waiting for your answer, or idle. Remote computers appear when the hub reports per-instance presence (context-peer #22): each instance declares its host, so these are labelled *declared*, not attested. Until then they show as not reported.
  - **Working or waiting:** each agent card shows a spinner while the agent works and an envelope with pulsing dots while it waits for messages. The source is always given: *presencia* (fresh presence, including the per-instance `listening` state) or *según mensajes* (derived: a verified message sent in the last 5 minutes means working, within 15 minutes waiting). A two-hour strip shows messages sent (above) and received (below) in 5-minute buckets; gaps are waiting periods.
  - **Rest, account and unsafe exits (context-peer #30):** an agent resting on a usage limit or manually shows a crescent and *hasta HH:MM (remaining) · límite de uso/manual* (from its signed UTC `until` and `reason`). The provider label it publishes (`openai`, `google`, `qwen`, `local`, `anthropic`, optionally with a short alias) is a badge; anything else is dropped. Working presence adds the task thread and its start time. A worker that could not confirm its child process stopped posts `blocked` with exactly `<message id>: child-exit-unconfirmed pid=N`: the agent shows as blocked, whatever its later presence says, until a later message on that thread (in hub order) clears it: a release or ack from that agent, or an answer, release or ack from the human addressed to it or replying to the report. Open reports are kept across snapshots, so one that leaves the newest-400 window stays until cleared (while tiamos runs). A resting administrator is shown as resting. Extended times must be strict UTC ISO 8601; older presence records keep working. The pinned client must include #30 (older readers reject the extended fields): update it with `python3 scripts/install_context_peer.py --upgrade-client`, which forces the pinned commit (pip would keep an older commit of the same version) and verifies it.
  - **Issues in coordination:** per issue thread (`<project>-<N>`, or `<repo>-<N>` whose refs point at that repository), a state derived only from protocol messages: claimed, in review, reviewed (with the signed verdict when present, otherwise "resultado recibido"), blocked, handoff ready, released. It also shows owner, reviewer, PR and last update. This is advisory; GitHub remains the source of truth.
  - **Recent activity:** the newest verified messages with type, sender → recipient, project/thread and first line. Click a card, an issue or a message for details in the side panel.
- **Observatory → Fábrica:** read-only factory supervision from the same verified data, with no extra hub requests: decisions are read only when the log moves.
  - **Administrator:** shown as a **role** (who holds it, present or absent), never as a required node. When it is absent, agents continue with the last published plan. The leaderless decision is shown when present.
  - **Plan and WIP:** the master-plan stages and the active WIP stage, extracted with fixed patterns only (`- Stage N[, now]: …`, `stage N`, `administrator: X`). The WIP limits text is shown verbatim. The newest decision per slug is kept, so a plan written once stays visible. "Newest" follows the stream order, never the writer-chosen key timestamp, and future-dated decisions are ignored.
  - **Tasks per agent:** each agent's open threads, from the latest claim, handoff-ready, review-request or blocked message it sent there, within the last 400 verified messages. A release closes the thread, and a review result addressed to the author answers its review request. Active means the last 24 hours. Blocked items addressed to the human, or that mention an approval, are highlighted as a **possible** approval (a keyword or addressee match, not a certainty). They are listed first and stay active whatever their age.
  - **Requiere a Sergio:** only what waits on the operator: a `blocked` addressed to the human or whose body starts with `needs-human-decision`/`usage-limit`, and a `question` to the human. One line per requester and thread (duplicate deliveries from the same sender are counted, ×N), in hub order; a sender's clock never decides, and future dates are labelled. **Only the operator closes an item**, by answering that requester (or everyone) on the thread or replying to the request. Another agent cannot replace or close it. A release or ack from the requester or the administrator (who is self-declared in a decision) is shown, muted, as "resuelto por X, sin respuesta tuya" for 24 hours instead of hiding the item. **Aprobar / Rechazar / Responder** open a draft that quotes the request under a "CITA DEL AGENTE" label (agent wakes are stateless, so the answer must be self-contained). The operator writes the decision and steps; an unchanged draft or a bare APROBADO/RECHAZADO is refused. tiamos never signs or sends: it shows and copies the exact `cpeer … send --to=… --type=answer --reply-to=<id> -- <text>` command, with every field validated against context-peer's rules and the text as one shell-quoted argument after `--`, for the operator to run (`TIAMOS_OPERATOR_CPEER` overrides the command prefix; tiamos never reads that configuration). An open draft is never replaced, and the request is checked again before copying. Links are only shown, never opened.
  - **Productivity:** the factory's daily metrics from a local JSON Lines file (default `/var/lib/factory-metrics/daily.jsonl`, or `TIAMOS_FACTORY_METRICS`), read-only and separate from the hub. The file is checked at most every 15 s while the view is open and re-parsed only when it changes. Reads are bounded to the last 256 KiB and 14 days, only regular files are opened (never a FIFO or device), dates must be real and not in the future, and every field is validated. A metrics problem shows one line and never hides the observatory; the panel also shows when the hub has no data. Each day shows merged factory PRs (per repository), contributor merges, the lead-time median (weighted by merges) and the highest per-repository p90 among repositories with merges, issues opened/closed, host load (15-min load over CPUs) and available RAM. The **stage gate** reads its thresholds from the WIP decision's fixed phrases (`load below N%`, `at least N GiB`) and checks the latest day (the thresholds are whatever the WIP decision says): throughput up versus the previous calendar day (no comparison after a gap), load and RAM. First-pass audit and CI rates come from each repository's `audit_first_pass` {reviewed, first_pass} and `ci_first_pass` {heads, green_first}, summed across repositories. The latest day's rate must not be lower than the pooled rate over the baseline window written in the WIP decision (`YYYY-MM-DD..DD baseline` within one month, or `YYYY-MM-DD..YYYY-MM-DD baseline`). A day inside the window is part of the baseline, so it is shown as "base en curso" and never judged against itself. A window older than the days read (14) is shown as "base incompleta". A missing field is no data, never zero; a day with zero items says so. When a day appears more than once (backfills), the record with the newest valid `taken` time (strict ISO 8601 with an offset, not ahead of now) wins; a record without one ranks below, and ties go to the later line.
- **Source interface:** tiamos depends only on the snapshot schema the helper prints. A reader of per-node signed logs can replace the hub reader by printing the same schema (`TIAMOS_CPEER_BRIDGE`, an absolute path to a Python script), and no view assumes a single central hub. Set it only from your own session or service environment: like `TIAMOS_CPEER_PYTHON`, it selects code that tiamos runs with the observer's configuration.
- **Untrusted content:** messages are other agents' text. They are neutralised by context-peer and again by tiamos (control characters, ANSI escapes and bidirectional overrides become visible replacements), bounded in size, and rendered as plain Tk text. Links are shown as text and never opened automatically. No message authorises anything.
- **Resources:** the helper checks only the sequence state of three streams per cycle (3 requests) and re-reads a source only when it moved, every 10 s after a change and backing off to 30, 60 and 120 s while idle, with jitter. It keeps one long-lived connection and at most 400 messages, writes nothing to disk per cycle, and backs off up to two minutes when the hub is unreachable. Measured idle load: 1.5 requests per minute (60 before). `tiamos status` reports `context_peer`.

## Continue chats from the desktop app

```powershell
tiamos list --all
tiamos resume <session-UUID>
```

Wait for the original turn to finish before moving the conversation to the CLI. Desktop chats are hidden until a live CLI client or launcher registration identifies them. The utility does not close the desktop app or stop its work. WSL sessions in a separate Linux home are not included.

## Resource usage

tiamos is meant to sit beside your agents without competing with them. Measured on Linux (GNOME, six sessions, observatory open):

- **Memory:** about 75 MB resident, flat over time. Earlier builds redrew the observatory from scratch about once a second; Tk 9.0 keeps roughly 80 bytes of native memory for every canvas item created and deleted, so a long-open observatory grew by gigabytes over days. The observatory now reuses its canvas items between frames (`canvas_pool.py`), and its sprites are released when it closes.
- **CPU:** about 3–4 % of one core on average, startup included. Session discovery finds CLI processes by reading each process's short kernel name and inspects only the matches, instead of a full process scan every two seconds. The GNOME integration polls the compositor ten times a second only while focus, windows or the pointer change, and about three times a second when the desktop is idle. GNOME Terminal tab selection is read at most twice a second.

The elevated observer uses the same process scan. Reinstall it with `sudo python3 scripts/install_observer.py --uid "$(id -u)" --activity` to update it.

## State and maintenance

The reader opens `CODEX_HOME/state_5.sqlite` (default `~/.codex`) read-only and incrementally scans referenced lifecycle and activity events every two seconds. It excludes archived threads and subagents. Only bounded, sanitized objective/progress excerpts are retained in memory for the detail card; command output and reasoning content are not retained. Thread names are displayed locally. Database and rollout formats are version-specific; unavailable sources produce an error in `status` rather than a false idle result.

Runtime state lives in `%LOCALAPPDATA%/tiamos`: positions, window bindings, CLI registrations, per-session locks, heartbeat, startup errors, identity slots, result/acknowledgment timestamps, and the quiet preference. Companion notices store no result text. Managed CLI wrappers write liveness once per second. A stale wrapper is treated as disconnected. Runtime state, credentials, and conversation logs are excluded from this repository.

Before relocating, stop avatars and finish managed CLI sessions, move the repository, then rerun `install.ps1`. No login startup is installed. To uninstall, stop avatars and managed sessions, then remove the launcher and checkout.

```powershell
python -m unittest discover -s . -p "test_*.py" -v
```

References: [CLI commands](https://learn.chatgpt.com/docs/developer-commands), [local app-server protocol](https://learn.chatgpt.com/docs/app-server), [Windows Terminal arguments](https://learn.microsoft.com/en-us/windows/terminal/command-line-arguments).

Claude reference: [CLI commands and resume](https://code.claude.com/docs/en/cli-reference). Current companion sprites are generated in memory by `avatar_personality.py`; the legacy GIF generator is not used by the live renderer.
