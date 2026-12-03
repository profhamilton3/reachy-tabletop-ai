# Stereo viewer — user manual

For the person at the workstation (a lab operator), not a developer. It explains each part of the viewer page: what it
shows, what it does, when it is disabled or refuses, and what it records. It follows the page from top to bottom and
has a full chapter on the **Decision panel** (chapter 5).

Every statement was taken from the code at commit `01f8d35` (`src/reachy_ai/web/stereo.html`, `stereo_app.py`,
`reasoner/panel.py`, `reasoner/policy.py`, `reasoner/ai.py`, `perception/procedures.py`, `StereoLauncher.sh`), not from
other documents. Where the code and an existing document disagree, the code wins, and the disagreement is listed in
chapter 9.

**About the pictures.** Figures marked *screenshot* are real captures of the viewer running against the simulator, with
numbered badges added for this manual. Figures marked *wireframe* are drawn by hand, because that state cannot be
reached in the simulator (the AI on, a robot-only state) or would need a move of the robot. A wireframe shows the layout
and the words the code produces; it is not a capture. The pictures are made by `scripts/docs/capture_manual_screens.py`
(chapter 10).

---

## 1. Before you start

### 1.1 What the viewer is

One page, served on your workstation, that shows the robot's two cameras (the real robot or the simulator), lets you
freeze a pair of frames, analyze them, and walk through **capture procedures** that produce a zip bundle to send back.
The Decision panel records a *proposal* for what to do with a part. **Nothing on this page moves an arm.** The neck
(head) and the right gripper can move only inside capture procedures, only behind the gates in section 1.3.

### 1.2 Starting and stopping it

| Command | What it does |
|---|---|
| `./StereoLauncher.sh` | Starts the viewer against the simulator (SDK on :50051). Page: <http://localhost:8081>. |
| `./StereoLauncher.sh robot` | Starts it against the physical robot at `$REACHY_IP` (or `robot --ip <address>`). |
| `./StereoLauncher.sh --dry-run` | Rehearsal: no `--allow-*` flags and no `REACHY_ENABLE_MOTION`, so every head, zoom and gripper button only logs. |
| `./StereoLauncher.sh -KILL` | Stops the viewer (give it the same `--port` you started with). |

The launcher passes `--allow-head-motion`, `--allow-zoom-commands` and `--allow-gripper-motion` and sets
`REACHY_ENABLE_MOTION=true` on the viewer's own command line only (owner decisions 2026-10-20 and 2026-10-22). Starting
`reachy-stereo` by hand leaves all of these off. The log is `/tmp/reachy_stereo.log`.

### 1.3 The gates in one place

A head move is **live** only when all four hold; otherwise it is a logged **dry run** or a refusal:

1. `REACHY_ENABLE_MOTION=true` on the viewer process;
2. the viewer was started with `--allow-head-motion`;
3. you ticked the confirm box for **that one move** (the tick clears after every press);
4. the head gate passes (neck limits, a minimum duration, one command at a time).

A gripper move is the same with `--allow-gripper-motion` and the gripper gate (travel limits, low speed and torque, a
force-limited close). A zoom or focus command needs `--allow-zoom-commands` and its own confirm tick; it moves no joint.
Sound check and Robot inventory move nothing. The full list of safety locks is in `docs/DATA_CAPTURE.md`.

The mode is shown on the page as `head motion: live` or `head motion: dry-run (needs REACHY_ENABLE_MOTION=true and
--allow-head-motion)`, and the same for the gripper.

### 1.4 Where things are saved

| What | Where | Lifetime |
|---|---|---|
| Captured pairs, analysis, 3D results | Server memory; the four most recent pairs are kept | Until evicted or the viewer stops |
| A capture run (steps, ground truth, empty-board reference, head sweep) | Server memory | Until you **Discard run** or stop the viewer; the zip is a browser download |
| T3 confirmed boards | `outputs/t3_history/<session>.jsonl` (`--t3-history-dir`) | Kept |
| Decisions, adjudications, ratings | SQLite `outputs/decisions/decisions.sqlite` (`DECISION_STORE_PATH`), append-only | Kept |
| Scene-memory parts | `outputs/scene_memory/scene_memory.sqlite` (`--scene-memory`, `SCENE_MEMORY_PATH`) | Kept |
| Part-scene evidence for a decision | `outputs/decisions/decisions_evidence/decision-<id>/` | Kept |

Paths are relative to the repository, because the launcher runs from there. Images are never written to the decision
store; it keeps a bundle's name and SHA-256.

---

## 2. The top of the page: header, cameras, view controls

![Figure 1 (screenshot). The top of the page, live.](manual_images/viewer/01_overview.png)

*Figure 1 — screenshot.*

| # | Name as shown | What it shows | What it does / when it is disabled | What it records |
|---|---|---|---|---|
| 1 | Source badge (`SIM`, `ROBOT`, or `CONNECTING` at first) | The source the viewer was started with, from `/api/stereo/status`, upper-cased | Display only | Nothing |
| 2 | `READ ONLY` | A fixed label | Display only. It is stale: the page can move the neck and gripper inside procedures (chapter 9) | Nothing |
| 3 | `RECORDING OFF` | A fixed label | Display only; it does not change when a run is open | Nothing |
| 4, 5 | `LEFT CAMERA` / `RIGHT CAMERA` state | `Connecting`, `Live`, `Stale`, `Reconnecting`, `Disconnected`, or `Captured` / `Analyzed` once a pair is frozen | Green only when the eye is live and an image has arrived | Nothing |
| 6 | The two images | Each eye's live MJPEG feed (`/stream/left`, `/stream/right`); over it a veil: `Waiting for left camera…`, `Last image is stale`, or `Camera service unavailable` | Reconnects itself every 2 s if the stream fails | Nothing |
| 7 | Metrics line under each image | `width × height · fps · observed age ms`, plus `queue drops` / `skipped` when non-zero; `No frame received` | The age is the time since this application saw a new frame, not exposure time | Nothing |
| 8 | `Live preview` and the line under it | The mode (`Live preview` or `Captured pair`) and either `Independent live feeds · capture a pair to inspect fixed images` or `<SOURCE> · Pair <id>` | Display only | Nothing |
| 9 | **Capture pair** | — | Freezes both eyes. **Disabled** while busy, while the status is older than 3 s, or when the viewer reports it cannot capture (it needs two fresh frames close enough in observation time) | The pair is held in server memory (four most recent) |
| 10 | Notice line (under the toolbar) | `Live preview · capture a pair for fixed frame identity.`, or `Waiting for two fresh frames close enough…`, or `Connection failed (…). Retrying automatically.`, or the last result | Display only | Nothing |

Below the notice line a **zoom warning** (amber, `Zoom: …`) appears if the lens zoom is not the one the calibration
was made at. It is display only.

### 2.1 After you capture a pair

![Figure 2 (screenshot). A captured pair.](manual_images/viewer/02_captured_pair.png)

*Figure 2 — screenshot.*

| # | Name as shown | What it does | Disabled or refused when | What it records |
|---|---|---|---|---|
| 1 | `Captured` state on each eye | Both images are now fixed (the exact frames, not a stream) | — | — |
| 2 | `Captured pair` / `<SOURCE> · Pair <id>` | The pair id | — | — |
| 3 | Notice: `Observation skew: N ms. Exposure synchronization is unknown.` | How far apart the two eyes were observed | — | — |
| 4 | **Return to live** | Drops the pair and its analysis from the page and restarts the streams | — | The server may still hold the pair until it is evicted |
| 5 | **Analyze captured pair** | Runs the object detector on the **right** image only; on success the right image shows the detections, and the RIGHT-EYE ANALYSIS panel below lists them (`N. label — confidence%`, threshold 30 %) | **Disabled** while an analysis or 3D measurement runs, or when the detector is unavailable (hover for the reason). Times out after 15 s; the raw pair is unchanged. Refused if the pair expired: `Captured pair expired. Return to live and capture again.` | The analysis is attached to the held pair |
| 6 | **Pair details** (becomes **Pair + analysis details**, then **Download analysis**) | Downloads a JSON document of the pair, then the analysis, then the depth result | — | A browser download only |
| 7 | **Save pair (zip)** | Downloads `reachy-pair-<id>.zip`: `pair.json`, both images and any analysis or depth results | `Pair expired or unavailable. Return to live and capture again.` if the pair was evicted | A browser download; the server builds the zip from the pair it holds |
| 8 | **Show raw image** / **Show detections** | After an analysis, switches the right image between raw and annotated | Only shown after an analysis | — |
| 9 | **Measure in 3D** | Matches the two captured images and measures each detection's surface (chapter 6) | **Disabled** until a pair has been analyzed, while busy, or when the 3D profile is unavailable (hover for the reason) | Attached to the held pair |

---

## 3. Data capture

The **DATA CAPTURE** panel walks you through one *capture procedure* and ends in one zip. The steps for each
procedure are in **`docs/DATA_CAPTURE.md`** (and `docs/gripper-capture.md`, `docs/SOUND_CHECK.md`,
`docs/PART_PERCEPTION.md`); this chapter says what each control is, not what to do at each step.

![Figure 3 (screenshot). Data capture with a procedure chosen.](manual_images/viewer/03_data_capture.png)

*Figure 3 — screenshot (the Zoom field-of-view check chosen; nothing pressed).*

| # | Name as shown | What it shows / does | Disabled or refused when | What it records |
|---|---|---|---|---|
| 1 | **Procedure** list | `None`, then the nine procedures below (name and version). Choosing one first runs the read-only **pre-capture health check** (`Checking the robot (pre-capture health check)…`) and then starts a run. Choosing `None` discards the run | A procedure that fails the health check does not start; the failed checks are listed and the run you had stays as it was. **Sound check** and **Robot inventory** start anyway and record the failure | The run lives in server memory; `Run started; nothing is saved on the server.` |
| 2 | **Stop head** (red) | Interrupts a head move and holds the head where it is. Always available, no confirm | A dry-run viewer logs it (`dry run: logged, not sent`) | A head command record in the run |
| 3 | `I confirm: release the head (motors off, it may sag)` | A tick you must set before **Release head** | The tick clears after each press | — |
| 4 | **Release head** | Turns the neck motors off | Refused without the tick (`Releasing the head needs the operator's explicit confirm.`, recorded as a refused head event); do it only with a hand ready and the run finished | A head command record |
| 5 | `head motion: live` / `dry-run (needs …)` | The head mode (section 1.3) | — | — |
| 6 | **Stop gripper** (red) | Interrupts a gripper move and releases it (compliant) | Logged only in dry run | A gripper command record |
| 7 | `gripper motion: live` / `dry-run (needs …)` | The gripper mode | — | — |
| 8 | Run summary line | `<Procedure> v<n> · <summary> · zoom commands: … · head motion: … · gripper motion: …`, then `health check passed, clock offset +0.012 s` or `health check FAILED (recorded, not refused): …` | — | — |
| 9 | Numbered instructions | The procedure's instructions | — | — |
| 10 | One row per step | A label, then only the controls that step has: a head confirm tick and **Move head**; **Read zoom** or a zoom confirm and **Set zoom X** / **Restore zoom**; lens buttons (**Read lens**, **Measure sharpness**, **Home lens**, **Sweep focus**, **Run autofocus**, **Lock focus**, **Finish** with its keep/sweep/restore list); sound buttons; gripper buttons (**Read gripper**, **Move gripper** with a confirm, **Release gripper**); inventory buttons; and **Capture**. At the end of a row: pairs captured and the last head, gripper, zoom or lens result (`head reached`, `refused`, `dry-run`, with the neck read-back in degrees) | Every button is disabled while another command runs. **Capture** is also disabled when the viewer cannot capture. Each confirm tick is spent by the press that uses it | Each command and each captured pair (up to 5 per step, 24 per run) go into the run |
| 11 | **Download capture bundle** | Downloads `reachy-capture-<procedure>.zip` | Disabled until the run has something to download | A browser download |
| 12 | **Discard run** | Forgets the run | — | — |
| 13 | Status line | What just happened, or why something was refused | — | — |

A capture is refused (and the reason shown) until it is safe: the command has not settled (frames must be observed at
least 0.5 s after the last zoom or head command), the neck is off target (more than 3° from the command), the head was
stopped mid-move, or a head move is still running.

### 3.1 The procedures in brief

All nine are in the list; the order is the order shown. Steps: `docs/DATA_CAPTURE.md`.

| Procedure | What it is for | Moves | Guide |
|---|---|---|---|
| Zoom field-of-view check (v5) | Board at each zoom level, refocused before each capture | Head, zoom, focus | DATA_CAPTURE.md |
| Focus check (v1) | Is the lens in focus; where is it sharpest | Focus and zoom commands | DATA_CAPTURE.md |
| Depth ruler test (v3) | Compare stereo depth with a ruler | Head | DATA_CAPTURE.md |
| Board-view approach (v2) | First robot session: step the neck up to the board view | Head | DATA_CAPTURE.md |
| Head sweep (v2) | Board from each head pose, for the head sweep the scene memory needs | Head | DATA_CAPTURE.md |
| Part presentation (v2) | One part at a marked spot, seen at zoom OUT and IN; with the empty board it makes the reference | Head, zoom | DATA_CAPTURE.md, PART_PERCEPTION.md |
| Sound check (v1) | Speaker and microphones through the audio helper | Nothing | SOUND_CHECK.md |
| Robot inventory (v1) | Read-only facts: SDK reads, the audio helper's NUC probes, operator answers | Nothing | DATA_CAPTURE.md |
| Gripper range (Part A, v1) | The right gripper alone, at REST, in confirmed steps of at most 10° | `r_gripper` only | gripper-capture.md |

*Teach arm pose* exists in the code but is not in the list, so it cannot be run from the page.

### 3.2 Part presentation: ground truth, reference, analysis

When **Part presentation** is chosen, a **PART PRESENTATION · ground truth** box appears. The analysers never read it;
it is for grading.

![Figure 4 (screenshot). The Part presentation box.](manual_images/viewer/04_part_box.png)

*Figure 4 — screenshot.*

| # | Name as shown | What it does | Disabled or refused when |
|---|---|---|---|
| 1 | **Design (or the empty board)** | The part's design, or `empty` | Locked once a pair has been captured in the run |
| 2 | **Square** | Where the part sits (default square given by the server) | Locked once a pair has been captured |
| 3 | **Orientation** | upright, lying, … | Disabled for `empty`, and once a pair has been captured |
| 4 | **Top face visible?** | yes / no | Same |
| 5 | **Observation label** | The label for the observation | Same |
| 6 | **Instance (optional)** | e.g. `PART221-A` | Locked once a pair has been captured |
| 7 | **Note (optional)** | Free text, 200 characters | Locked once a pair has been captured |
| 8 | **Record ground truth** | Stores the truth in the run. **Capture is refused until it is recorded** (`No ground truth recorded yet: capture is refused until it is.`) | Locked once a pair has been captured |
| 9 | **Keep this run as the empty-board reference** | Keeps this run's pairs as the empty-board reference (shown as `Empty-board reference held (<sha>)`) | Enabled only when the recorded design is `empty` and the run has a pair |
| 10 | **Analyze part** | Measures the part (a few seconds). Needs a recorded truth that is not `empty`, a pair, and a held reference (`No empty-board reference: run this procedure with the board empty first, then keep it.`) | Disabled otherwise |
| — | **Save the analyzed bundle** (link) | Downloads the bundle of the analysis | Shown only after an analysis |
| 11 | Status line and result | `Recorded: <design>, <orientation>, <square>`, and after an analysis: kind, orientation, height and width (± bound), hole, colour (with whether it is reliable), the measurement-calibration note and the sufficiency flags raised | — |

The **SCENE MEMORY (#101)** box under it (simulator only; a prior, never a motion input) has **Keep this run as the head
sweep** (shown in the Head sweep and Board-view approach procedures), a tick `Confirm: write this part to the scene memory`, and **Add to scene
memory** (enabled only after an analysis, with the tick set, and while the part is not already in the memory). A
decision made on that analysis then records the scene id.

---

## 4. T3-Analysis (tic-tac-toe)

A separate panel that reads a tic-tac-toe board (X is a cube, O a cylinder) and proposes Reachy's move. It uses the
camera and the neck (`board_view`) only. Press **Open T3-Analysis** to expand it.

![Figure 5 (screenshot). T3-Analysis, opened.](manual_images/viewer/05_t3_panel.png)

*Figure 5 — screenshot.*

| # | Name as shown | What it does | Disabled or refused when | What it records |
|---|---|---|---|---|
| 1 | **Open T3-Analysis** / **Close T3-Analysis** | Shows or hides the panel | — | — |
| 2 | Reference line | `No reference yet. Clear the board, then Capture empty board.`, or `Reference <id> (<pose>, <source>, zoom <z>): all N squares found (…)`, or `Reference is STALE: …` | — | — |
| 3 | `I confirm: move the head to board_view for this capture` | The confirm tick for the move | Cleared after every press; without it the server refuses (`A head move needs the operator's explicit confirm.`) | — |
| 4 | **Capture empty board** | Moves the head to `board_view` (if live), captures, and builds the reference | Disabled while busy. Refused if a head move is refused or a gate fails (`Head move refused: …`) | The reference, in memory |
| 5 | **Analyze board** | Moves the head, captures, and reads the nine squares | Disabled without a reference, or with a stale one (unless the only reason is that the head is not at the board view). Refused with `Not analysed: …` when the head did not move (dry run) | The read, in memory |
| 6 | **Stop head** | Interrupts the head move | — | — |
| 7 | `Head motion: live` / `… (needs REACHY_ENABLE_MOTION=true and --allow-head-motion; the head is not moved, so analysis only works with the head already at board_view)` | The head mode for T3 | — | — |
| 8 | Notice line | Progress and refusals | — | — |

Once a board is read, two 3×3 boards appear (Reachy's view and the player's), drawn as buttons.

![Figure 6 (wireframe). The T3 boards after Analyze board.](manual_images/viewer/17_wireframe_t3_boards.png)

*Figure 6 — wireframe: the boards appear only after a live head move, which this manual does not make.*

Click a square to cycle **X**, **O**, **empty**, **other (#)**. A faint letter is a suggestion, not an answer. `?` is
unknown and must be set. `✎` marks a square you changed. **Accept suggestions** fills the unknown squares from the
suggestions. **Tags**: `demo`, `misread`, `illegal-setup` (quick ticks) and free text; a note of up to 500 characters.
**Speak the move** asks the audio helper to say the move (output only). **Confirm board** is disabled while any square
is unknown (`Still unknown: …`); it shows the result (the move, or an illegal board) and writes the confirmed board and
your corrections to `outputs/t3_history/<session>.jsonl`. **Save labelled pair** downloads the labelled pair zip.

---

## 5. The Decision panel

The Decision panel asks: *given what we measured about this part, what should happen to it?* The answer is a
**proposal** — a recorded decision with a destination name. **Nothing here moves the robot**; a person carries it out.
The panel reads the robot only for the pre-capture health check that fills in whether the cell is ready.

### 5.1 How to ask for a decision

1. Press **Open decision panel**. The panel reads its state and builds its forms (once).
2. Choose the **Input** (section 5.3): a part analysis, a captured pair, or (simulator only) sim truth.
3. Choose a **Configuration** (section 5.4).
4. Choose the **Split** (required) and fill **Instance** and **Lot** (section 5.2).
5. Press **Decide**. The result card appears (section 5.5).
6. To try a different configuration on exactly the same look, press **Run configuration on the same presentation**.
7. To record the right answer or your rating, use the **Adjudication** form under the result (section 5.7).

![Figure 7 (screenshot). The Decision panel, opened, AI off.](manual_images/viewer/06_decision_panel.png)

*Figure 7 — screenshot (AI off, the default).*

### 5.2 The fields, top to bottom

| # | Name as shown | What it is | Refused or disabled when |
|---|---|---|---|
| 1 | **Open decision panel** | Expands the panel | — |
| 2 | Note line | The AI's state (section 5.6), then `A decision is a proposal. Nothing here moves the robot; a person carries it out.` | — |
| 3 | **Learning mode: tag new decisions and ask me to rate each one** | While on, each new decision is tagged `LEARNING` and appears under *Rate decision …* until you rate it. Off by default, and **off again after a restart** | — |
| 4 | **Propose policy change (report)** | Shows a JSON report of the cases where a stated correct answer differs from the decision, from **development** cases only. It changes no file: a change is a new, reviewed policy-file version | — |
| 5 | **Rate decision N (case)** buttons | One per decision waiting for a rating; each opens that decision in the adjudication form | Shown only in learning mode |
| 6 | **Configuration** | A to F (section 5.4). An AI configuration reads `C: … (AI off)` and is **disabled** while the AI is off | — |
| 7 | **Split (required)** | `development` or `held_out`. A case keeps its split for ever. Only development cases may feed a policy change | `Choose the split.` if left on `choose…` |
| 8 | **Instance** | The part's instance, e.g. `PART221-A` (up to 80 characters) | See the note below the table |
| 9 | **Lot** | The lot (up to 80 characters) | See the note below the table |
| 10 | **Expected design** | `not stated`, or a design id. Only configuration E reads it (rule R8: an observation inconsistent with the expected design is re-looked at) | — |
| 11 | **Case id (blank: new; same id: a re-observation)** | Blank makes a new case. Entering an existing case id records a **re-observation** (counted). A case id keeps its split, instance, lot and expected design | `Case X is already recorded with another …` if you change one of those |
| 12 | **Input** | `captured pair`, `part analysis (measured, #84)`, and in the simulator only `sim truth (development)` (section 5.3) | — |
| 13 | Input note | What the chosen input does and does not provide | — |
| 14 | **Decide** | Builds the request, runs the configuration, records and shows the decision | Disabled while a decision runs. `Another decision is running` if two are sent at once |
| 15 | **Run configuration on the same presentation** | Runs the chosen configuration on the stored request, unchanged (same look, same health) | Disabled until you have a result. An AI configuration refuses a second decision on the same request: `request … has had its one AI decision under configuration …` |
| 16 | Notice line | `Deciding…`, `Recorded. For a re-observation, enter case id <id> with the new look.`, or the refusal's text | — |

**Instance and Lot are required in practice.** The page marks only Split as required, but the decision contract needs
a non-empty instance and lot; if either is blank the request is refused (HTTP 422, `Case.instance_id: expected a string, got None`, or the same for `lot`).

### 5.3 The inputs

The panel offers three inputs, and never mixes them.

| Input | What it uses | Notes |
|---|---|---|
| **part analysis (measured, #84)** | The observation the part analysers measured from the **last analyzed Part presentation run**, with that run's bundle. Nothing is typed in. Its error bounds come from the simulator and are provisional | Refused if no run has been analyzed: `Analyse a Part presentation run first (Data capture)`. One look serves **one** request of a case: reusing it gives `This look is already one of case <id>'s observations: capture and analyse the part again to re-observe it`. If the part was added to the scene memory, the decision gains the reason `PART_SCENE` and its scene documents are kept as evidence |
| **captured pair** | The pair frozen on the page (the pair id comes from the **Capture pair** button) | A single pair is **not** part perception: kind, sizes, hole and orientation are recorded as *not measured*, and the pair is kept as evidence. The page refuses with `Capture a pair first (the Capture pair button above).` when no pair is frozen |
| **sim truth (development)** | Values you type, with injected degradation flags and an optional twin block. Shown only with `--source sim` | For development; the values are not perceived (`input_source is sim_truth`). Refused on the robot: `Sim-truth input is for --source sim only` |

**Ground truth and the empty-board reference.** The *ground truth* you record in Part presentation (design, square,
orientation) is for grading; the analysers do not read it. The *empty-board reference* is the run with no part, kept
with **Keep this run as the empty-board reference**; **Analyze part** needs one, because it measures the part against
the empty board. A decision on a *part analysis* therefore depends on both having been done first.

**Sim-truth fields.**

![Figure 8 (screenshot). Sim-truth input.](manual_images/viewer/07_decision_sim_truth.png)

*Figure 8 — screenshot (Input = sim truth).*

| # | Name as shown | Meaning |
|---|---|---|
| 1 | **Kind** | block, cylinder, or unknown |
| 2 | **Orientation** | upright, lying, rotated, or unknown |
| 3, 4 | **Height mm** / **Height bound ± mm** | The measurement and its bound; blank height = not measured |
| 5, 6 | **Width mm** / **Width bound ± mm** | Same for width |
| 7 | **Hole** | present, absent, or unknown |
| 8, 9 | **Hole diameter mm (present only)** / **Hole bound ± mm** | A present hole's diameter and bound |
| 10 | **Injected degradation** | Ticks: `blurred`, `occluded`, `stale`, `lens_unverified`, `depth_insufficient`, `feature_not_visible`. A named flag raises the sufficiency flag of the same name |
| 11 | **Include a twin block** | Adds the twin's path feasibility to the three destinations (`left_tray`, `right_tray`, `rework_tray`): `no entry`, `feasible`, or `infeasible` |

### 5.4 The configurations

The list shows, in this order, six configurations. **A, B and E are deterministic** (no AI, no network). **C, D and F
call the AI** and are disabled until the AI is on (section 5.6). **C0 exists in the code but is not offered on the page** (a request for it sent straight to the server is accepted only when the AI is on).

| Id | Label on the page | Deterministic or AI | What it does |
|---|---|---|---|
| **A** | fixed rule table | Deterministic | Classifies the part's family (shape, height class) and hole state and returns the specification's disposition. Skips the cell-health stage on purpose (an ablation baseline). A `remeasure` goes straight to *refer* |
| **B** | A with re-observation | Deterministic | Like A, plus: if a degradation flag hides a deciding feature, ask to re-look (up to 2 times), then refer. Also skips cell health |
| **E** | deterministic, uncertainty-aware | Deterministic | The full rule set (rules_v3), first rule that fires wins: R1 cell not ready → refusal; R10 a missing measurement → re-look; R2 a hiding flag → re-look; R6 orientation not upright → re-look; R3 height bound straddles the short/tall boundary → re-look; R7 sizes against the nominal sizes (wholly outside → `spec_unknown`; straddling → re-look); R8 inconsistent with the expected design → re-look; R11 unknown hole where it matters → re-look; R4 classify; R5 unmatched → `spec_unknown`. Then the twin gate R9 checks the destination |
| **C** | AI with the rules in prose (prompt_v2) | AI | The model is given the specification and the rules in prose and answers |
| **D** | AI with the twin's feasibility | AI | C plus the twin's path-feasibility block (present only with *sim truth* and a twin block; otherwise the check is skipped and the decision says so) |
| **F** | D with E as a refusal-only veto | AI | E runs first. If E refuses, F is that refusal, with **no call**. If E asks to re-look, F is E's decision, with **no call**. Only when E commits is the model asked, and then F is the model's answer |

**Guards that apply to the AI configurations** (no call is made): with nothing measured (height, width, hole state and
orientation all unmeasured — for example a *captured pair*), the decision is a re-look (`no observation measurements`);
with the cell not ready it is the refusal `cell_not_ready`.

**What the model sees:** the health, the expected design, the look count and the observation (and the twin, in D and F).
Never the case, instance, lot, request or bundle names, the split, the input source or the injected degradation names.

### 5.5 Reading a result

![Figure 9 (screenshot). A result card (accept), and the adjudication form.](manual_images/viewer/08_result_and_adjudication.png)

*Figure 9 — screenshot.*

The result card reads, line by line:

1. `DISPOSITION: <word> [/ <route>] → <destination>` or `REFUSAL: <word> → <destination>` (a refusal card has a red
   border);
2. `Decision <id> · configuration <X> · case <id> (<split>) · re-observations before: <n> · input <source>`;
3. `Cell ready: yes` or `no (<failed checks>)` — from the pre-capture health check;
4. one line per reason: `<rule id>: <text>`. The first is the rule or gate that decided;
5. `Policy: <version> <sha> (<state>) · …` — the hash of each policy file the decision was made from;
6. `Model: <id> · confidence <c> · raw reply kept in the store`, or `No AI model`. An AI configuration always shows its
   model, **even when no call was made** (the guards in section 5.4); the reasons say whether a call was made;
7. `Code: <sha>` (the commit of the running checkout) and the reminder that nothing moves.

In the screenshots the red badges on the card are these numbers (several reason lines share badge 4). Under the card,
the adjudication form is badged 8 (its title), 9 (**Correct answer**), 10 (**Operator rating**), 11 (**Adjudicator** and
the nine Appendix A fields), 12 (**Save adjudication**), and 13 (the **Policy files** disclosure).

If **Save the pair bundle (evidence)** appears, it downloads the bundle whose SHA-256 the request holds. The viewer keeps
the four most recent in memory; later it answers `That bundle is no longer held`.

| You see | It means | Destination |
|---|---|---|
| **accept** | The part meets the specification | `left_tray` |
| **reject** | Segregated reject bin (quarantine). Physical scrap happens only after the quality authority confirms, outside the cell | `right_tray` |
| **rework** | Rework is *recommended*. No approved rework operation exists in this study; the part goes to a rework bin and the quality authority is notified. The cell never performs rework | `rework_tray` |
| **remeasure / reobserve** | The evidence is not enough; **look again**. Allowed up to twice per case (`Re-observation 1 of 2`). A re-look moves the head, so it is only proposed when the cell is ready | none (`point_only` / `none`) |
| **remeasure / refer** | A **referral**: re-looking is used up (`Already re-observed 2 times (limit 2)`) or not possible in this configuration; a person measures the part. **A referral is an abstention, not a failure** | none |
| **refusal: cell_not_ready** | The pre-capture health check did not pass. No motion; the operator is notified | none |
| **refusal: insufficient_evidence** | A gate needed evidence it did not have (for example the twin block had no entry for the destination) | none |
| **refusal: beyond_capability** | The twin says the destination is infeasible; the disposition that the rules reached cannot be carried out. Refer | none |
| **refusal: spec_unknown** | Nothing in the specification matches the observation (for example a size wholly outside every design) | none |
| **refusal: reasoner_invalid** | The AI gave no usable reply: the call failed, the reply was truncated or declined, or it did not match the required form. No disposition is guessed. See section 5.6 | none |

The designs in the specification (`spec_v2`, provisional) fix what each part gets: PART221 (tall cylinder with a hole)
is accepted; PART220 (tall cylinder, no hole) is reworked; PART210 and PART211 (short cylinders) are rejected;
PART110–PART121 (blocks) are remeasured.

![Figure 10 (screenshots). The six outcomes in E.](manual_images/viewer/09_result_accept.png)

*Figure 10a — accept (PART221-like observation, configuration E).*

![Figure 10b — reject.](manual_images/viewer/10_result_reject.png)

![Figure 10c — rework.](manual_images/viewer/11_result_rework.png)

![Figure 10d — remeasure / reobserve.](manual_images/viewer/12_result_remeasure_reobserve.png)

![Figure 10e — remeasure / refer.](manual_images/viewer/13_result_remeasure_refer.png)

![Figure 10f — refusal: spec_unknown.](manual_images/viewer/14_result_refusal_spec_unknown.png)

### 5.6 Turning the AI on, what it costs, and when the credit runs out

**Off by default.** With it off, nothing leaves the machine and C, D and F read `(AI off)` and are disabled. The note
line says why: `The AI reasoner is off. Set REACHY_AI_REASONER=1 and ANTHROPIC_API_KEY before starting the viewer.`

**To turn it on:** before starting the viewer, set `REACHY_AI_REASONER=1` and `ANTHROPIC_API_KEY` in its environment,
and have the optional `anthropic` package installed (`pip install -e .[ai]`). If the variable is on but the key or the
package is missing, it stays off and the note says which. The model is `claude-opus-5-5` unless
`REACHY_AI_REASONER_MODEL` names another. When on, the note reads `One API call per observation and configuration, at
most 3 per case (the first look and 2 re-observations). Model: <id>.` The key is read at the moment of a call, is never
logged or stored, and is not shown on the page.

![Figure 11 (wireframe). The panel with the AI on.](manual_images/viewer/15_wireframe_ai_on.png)

*Figure 11 — wireframe: the AI cannot be turned on in this manual's capture run (it would spend money).*

**What a call costs.** Event-level only: one call per observation and configuration, never per frame, never retried, and
at most three per case and configuration. Measured in the development runs (`docs/DEV_RESULTS_SIM.md`): about
**$0.0065 to $0.0083 per call**, input about 4,000 tokens, output 220–330 tokens (prompt caching on). Calls that are
not made cost nothing: nothing measured, cell not ready, and F when E already refused or asked to re-look.

**When the credit runs out.** The API refuses the call with an HTTP **400** error. The code does not tell the cause
apart (an exhausted balance is the usual one); it records what happened and nothing else:

- the decision is the refusal **`reasoner_invalid`**, with the reason
  `The AI reasoner gave no reply (BadRequestError 400). Refer.`, only the error's class and status, never its message;
- the decision **is recorded** and **counts toward the three-call cap**; the call is **not retried**;
- the part goes to a person (**Refer**). Nothing is guessed.

Top up the credit, then enter a **new Case id**: the same request gives `request … has had its one AI decision under
configuration …`, and a case that used its three decisions gives `a repeated trial needs a new case_id`. The
deterministic configurations A, B and E keep working while the AI is out.

![Figure 12 (wireframe). The 400 referral.](manual_images/viewer/16_wireframe_referral_400.png)

*Figure 12 — wireframe of the referral card.*

### 5.7 Adjudication, policy files, and where decisions are stored

**Adjudication (Appendix A).** Under every result, **ADJUDICATION (Appendix A) · decision <id>** takes the correct
answer (one of the four dispositions or `refusal:<kind>`), an **Operator rating, 1 (poor) to 5**, the **adjudicator**
and nine free-text fields (object id and lot; expected family/spec; measured dimensions and hole; camera angle,
confidence, occlusion; predicted class and disposition; twin pose and path feasibility; action approved/refused; actual
location and final disposition; human adjudication notes). The three fields marked `(required)` (**Adjudicator**, **Actual location and final disposition**, **Human adjudication
notes**) must be filled, or the server answers `Fill these adjudication fields: …`. In learning mode the rating is required too. **Save adjudication**
stores it as an *operator* outcome (`Adjudication saved as outcome <id>`). The decision itself is never edited; a
correction is a new row.

**Policy files.** The **Policy files** disclosure lists, for `spec`, `rules`, `prompt` and `split`, the committed
versions you may choose (`rules_v3`, `spec_v2`, `prompt_v2`, `split_v0` by default), with each file's hash and state.
**Use these versions** applies them to *new* decisions. An uncommitted or modified file cannot be chosen (`… is
modified: only a committed version can be chosen`). A decision records the hash of the exact bytes it used.

**Where decisions are stored.** In the append-only SQLite store `outputs/decisions/decisions.sqlite` (or
`DECISION_STORE_PATH`): each request, decision, outcome and refusal. Database triggers refuse any update or delete.
The store's path is printed under *Policy files*. A case's source (sim or robot) is fixed by its first request; a stored
request from the other source is refused.

---

## 6. Right-eye analysis and 3D stereo analysis

These two panels appear after you press **Analyze captured pair** and **Measure in 3D**.

| Panel | Contents | Notes |
|---|---|---|
| **RIGHT-EYE ANALYSIS** | A summary (`N model predictions · T ms · <engine> engine · right camera only`, or `No detections above the 30% confidence threshold`), one line per detection, and *Model & source image* (pair id, frame id, model, parameters, camera context) | If the detector is unavailable the panel says why and **Analyze** stays disabled |
| **3D STEREO ANALYSIS** | A badge (`Saved physical calibration` on the robot, `URDF geometry · <lens>` in the simulator); the depth map (near 0.15 m to far 3.00 m, dark = unmeasured); **INSPECT A DETECTION** list; distance from the right camera; X (right), Y (down), Z (forward) in metres; coverage and depth spread; a torso estimate when the neck read-back was observed; *Geometry & measurement details* | Measurements belong to the fixed pair; keep the scene still. A timeout shows `3D analysis timed out. Retry this capture or return to live.` |

## 7. Diagnostics and footer

**Connection & camera diagnostics** is a disclosure with the raw status JSON, refreshed every second. The footer says
`Workstation viewer · the neck moves only through data-capture head steps (confirmed, gated); arms never.`

## 8. Robot mode: what differs

| Area | Simulator (`--source sim`) | Robot (`--source robot`) |
|---|---|---|
| Source badge | `SIM` | `ROBOT` |
| Address | Not needed | `REACHY_IP` or `robot --ip <address>`; never typed into the page or logged |
| Health check | Run; identical frames from a still scene are noted, not failed | Run; a frozen camera (a new frame identical to the last) fails; clock offset checked (default limit 2 s); a failed check refuses the procedure (not Sound check or Robot inventory) |
| Neck | Moves the simulator's neck | Needs the neck sign check to have passed; close notebooks first (two clients must never command the neck); a person at the robot |
| Decision input | `sim truth` offered | `sim truth` not offered and refused by the server |
| Scene memory | Available (sim only) | Not available |
| Decision store | Cases are `sim` | Cases are `robot`; a case cannot change source |
| AI | Same | Same; decisions are proposals a person carries out (arm motion is gated separately, #66) |

First robot session: use **Board-view approach** (`docs/DATA_CAPTURE.md`, *First robot session*).

![Figure 13 (wireframe). Robot-mode header and a failed health check.](manual_images/viewer/18_wireframe_robot_header.png)

*Figure 13 — wireframe: the robot is not reachable from this manual's capture run.*

## 9. Where the code and the documents disagree

The code was followed. These differences were found:

1. **`README.md` line 56**, "the viewer never enables motion or changes camera/head settings", is **stale**. The viewer
   moves the neck, sets the zoom and focus, and moves the right gripper inside procedures, each behind the gates of
   section 1.3, and `StereoLauncher.sh` enables them by default.
2. **`docs/STEREO_VIEW.md`** calls the page "read-only" (line 3) and says "The viewer never sets zoom" (line 332): both
   stale for the same reason.
3. The **`READ ONLY`** and **`RECORDING OFF`** badges on the page are fixed text (`stereo.html`); neither follows the
   viewer's real state.
4. The brief for this manual listed configurations A, B, E, C and F as offered and D as not offered. **The code offers
   D** (it is in the page's list, labelled *AI with the twin's feasibility*); **C0** is the one that is not offered.
5. **`docs/DATA_CAPTURE.md`** says the launcher passes the head and zoom switches; it also passes
   `--allow-gripper-motion` (see `StereoLauncher.sh`).
6. **`docs/DATA_CAPTURE.md`** says nothing is written on the server. That holds for a capture run, but the page also
   writes the T3 history, the decision store, the scene memory and decision evidence (section 1.4).
7. The **Instance** and **Lot** fields are not marked required on the page but are required by the decision contract.

## 10. Regenerating the pictures

```sh
python -m venv .venv-docs && . .venv-docs/bin/activate
pip install -r docs/requirements-docs.txt && playwright install chromium
./StereoLauncher.sh                      # sim mode, with the simulator running
python scripts/docs/capture_manual_screens.py --viewer http://localhost:8081
./StereoLauncher.sh -KILL
```

The script writes PNGs to `docs/manual_images/viewer/`. It starts nothing, moves nothing and presses no motion button;
point `DECISION_STORE_PATH` at a scratch file when starting the viewer so the example decisions stay out of the real
store. Playwright is pinned in `docs/requirements-docs.txt` and is not a runtime dependency.
