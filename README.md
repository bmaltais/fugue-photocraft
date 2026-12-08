# fugue-photocraft

Use [Fugue](https://github.com/bmaltais/fugue) from inside [PhotoCraft](https://github.com/storytold/photocraft): select an area, give a prompt, and the result comes back as one masked layer that one undo removes. Fill, Remove, Expand, Upscale, Cutout, Create (a picture from words), Select by words and Select subject are there, a fill or a Create layer can make up to 4 variations to choose from, and a Create as a new image opens up to 4 pictures.

The companion talks to PhotoCraft over its local control channel (`photocraft --control`) and to Fugue through its command line (`fugue canvas act`). Nothing runs inside PhotoCraft itself: its own plug-ins are sandboxed WebAssembly filters with no network or file access.

Status: the core and the command line work, the five actions run, and `--json` gives a panel in Fugue everything it needs (bmaltais/fugue#847). Supports PhotoCraft 0.24.x (nothing to start) and 0.23.x (through `launch`) on Linux.

## Use

You need Python 3.10 or newer (standard library only), [uv](https://docs.astral.sh/uv/), PhotoCraft 0.23 or 0.24 and Fugue with the models of the actions you use (`fugue model get generative-fill`, and so on; `fugue canvas actions` says what each needs).

**PhotoCraft 0.24.** Turn on its agent connection once: close PhotoCraft, set `connectAgents = true` in the `[integrations]` section of its `config.toml`, and open it again. Nothing else. (0.24.0-rc.2's Preferences › AI Integrations saves a Control Port but does not turn the connection on, on Linux without the ArtCraft Launcher.) PhotoCraft then publishes where to reach it (`agent-connection.json` in its settings folder, `$PHOTOCRAFT_CONFIG_DIR` or `~/.config/photocraft`), and the companion finds a running PhotoCraft by that, with no `launch`. It uses the folders PhotoCraft gives agents (Preferences' read and write folders, else `Documents/ArtCraft/Agents/PhotoCraft`), in a `fugue-photocraft` subfolder of each that is removed again after the job. A PhotoCraft that is open but not letting programs in is reported as `agent_link_off`, with these steps as the reason.

**PhotoCraft 0.23** has no such connection: `launch` starts it with the control channel on.

```sh
uv sync                                   # once, in this folder
uv run fugue-photocraft launch            # 0.23 only: starts PhotoCraft with its control channel on
# in PhotoCraft: open a picture and select an area (any selection tool)
uv run fugue-photocraft fill --prompt "a tall potted fern" [--seed 7]
```

`python3 -m fugue_photocraft ...` runs the same command line, for a program that bundles the package.

Both routes authenticate by challenge: the control token is never sent, and the companion checks PhotoCraft's proof that it holds the token before it answers, so whatever else holds the port gets nothing. A connection file left by a crashed PhotoCraft (its process gone, or nothing on its port) counts as not running.

`fill` takes the active document's selection, hands the area and its surroundings to Fugue, and pastes Fugue's fill back as one new layer with a layer mask, exactly where it belongs. One undo (Ctrl+Z) removes it. Your layers are never touched.

- `launch [-- PHOTOCRAFT ARGS]` starts PhotoCraft on a free loopback port with a private token file (`$XDG_RUNTIME_DIR/fugue-photocraft/`, mode 0600) and an exchange folder (`$XDG_CACHE_HOME/fugue-photocraft/exchange`) as its only automation folders, and records them for `fill`. Anything after `--` goes to PhotoCraft (a picture to open, `--safe-gpu`). If PhotoCraft is already running it will not open the control port: close it first. It starts the PhotoCraft the menu starts: `$PHOTOCRAFT_BIN` if set; else the program in the `Exec` line of the `ai.storyteller.photocraft.desktop` menu entry (the first found in `$XDG_DATA_HOME/applications`, then each `$XDG_DATA_DIRS/applications`; PhotoCraft's AppImage installs it), if that program can run; else `photocraft` on `PATH`. So an AppImage you launch from the menu wins over an older package left on `PATH`. It prints which one it started.
- `fill` works on a rectangle, an ellipse, a lasso or any other selection. It uses your Fugue as it is: `fugue` on `PATH`, or the one in `FUGUE_BIN`, with your own Fugue home.
- Ctrl+C cancels Fugue's run and leaves the document as it was.
- You can keep working on the picture while Fugue works (paint, delete layers, hide them): the result is a new masked layer placed by its offset, so it still lands where it belongs, and one undo still removes just it. Only three things stop the paste: the picture was closed, another picture is the active one, or the picture changed size (a crop, Canvas Size, Image Size). Then nothing is pasted: the reason says so first ("Fugue's result is ready, but the picture changed size, so it was not pasted."), the result is kept as a PSD in `$XDG_CACHE_HOME/fugue-photocraft/results/`, the command says where and exits non-zero.
- Fugue's own errors (a missing model, no helper) are shown in Fugue's words.
- Exit codes: 0 done, 1 failed or refused, 2 bad arguments, 130 cancelled.

## Actions

`fugue-photocraft actions` lists them; `fugue-photocraft run ACTION [--prompt TEXT] [--seed N] [--input NAME=VALUE]...` runs one on the active document. `fill [--prompt TEXT]` is a name for `run fill [--prompt TEXT]`.

| Action | Selection | Prompt | Inputs (default first) | What comes back |
| --- | --- | --- | --- | --- |
| `fill` | required | optional | `strength` 10 to 100; `repaint_margin` 0 to 50; `model` | one masked layer; `--count 2` to `4`: that many, in one group |
| `remove` | required | no | `repaint_margin` 0 to 50; `model` | one masked layer, the selection filled from its surroundings |
| `expand` | ignored | optional | `ratio` none, original, 1:1, 5:4, 4:3, 3:2, 16:9; `orientation` landscape, portrait (for 5:4 to 16:9); `side` right, left, top, bottom and `amount` 25%, 50% (for `ratio` none) | the picture grows on one side, or to the shape on both sides, held in the middle; the new area and its seam are one new layer (a big jump is rounds of Fugue's, one pair of layers each); `model` |
| `upscale` | ignored | no | `method` fast, best; `scale` 2x, 4x (fast) or 2x, 3x (best) | a new document, "NAME (upscaled 2x)"; the original is untouched |
| `cutout` | optional | no | | one masked layer, with the layers under it hidden so the background is gone: Fugue's Remove Background on the selection, or on the whole picture without one |
| `select` | optional (the area to look in) | required | | PhotoCraft's own selection: what the words name, replacing the one there |
| `select-subject` | ignored | no | | PhotoCraft's own selection: the picture's main subject, replacing the one there |
| `create` | optional (a layer only) | required | `size` square, landscape, portrait; `result_as` image, layer; `model` | `image`: a new document named by the prompt's first words, the original untouched; `layer`: one layer in the selection's box (the whole picture without a selection), with the selection's shape as its mask; `--count 2` to `4`: that many new documents ("... (1 of 2)"), or one group of layers |

- `--count N` (`fill` and `create`, 1 to 4, default 1) makes N variations in one job: see [Variations](#variations). `actions --json` says which rows take it: such a row has `"count": {"max": 4}`, the others have no `count` key. A count the row does not take is refused in words.
- **Fill with no prompt** (OpenFill's empty prompt) fills the selection from what is around it: `fill` with no `--prompt`, or only blanks, sends none and Fugue's Generative fill answers with its fallback instruction (the one Remove uses). `--input strength=N` (`fill`, a whole number 10 to 100, default 100) is Fugue's Generative fill strength over 100, the sampler's noise level (0.1 to 1; OpenFill's GIMP slider): 100 is the full redraw Fill always made and sends nothing, below it more of what is under the selection stays (`--set strength=0.7` of `fugue canvas act`). Another value is refused in words.
- `--input repaint_margin=N` (`fill` and `remove`, a whole number 0 to 50, default 0) is Fugue's Repaint margin: how far the mask grows round the selection, in percent of its larger side (OpenFill's `grow_percent`; needs Fugue's Canvas Region 1.5.0). It is `--set repaint_margin=N` of `fugue canvas act`, and 0 sends nothing, so an older Fugue is unaffected. Another value is refused in words.
- `--input model=NAME` (`fill`, `remove`, `expand` and `create`) names the model file the action's diffusion model is read from, as `--set model=NAME` of `fugue canvas act` takes it (the file's name in its model folder). Empty, the default, sends nothing: the action runs its own model. The companion does not know which files fit: Fugue does, and its panel offers them (the models of the same family on this computer, and the ones it can download), so `actions --json` lists the input as `{"name": "model", "choices": [], "default": "", "model": true, "advanced": true}` and a program asks Fugue for the names. A name Fugue does not have is Fugue's refusal, with the names it has.
- **Where it runs** (`run` and `fill`; OpenFill's remote GPU and cloud services): `--on NAME` (a paired or SSH host or a RunPod instance of Fugue's, or `local` for this computer only, or `auto`), `--provider NAME` (a cloud service that can run the whole action), `--fetch-missing` (a host that lacks the models gets them from their sources first, the run is then "download and run"), `--use-host-files` (a host uses its own file of a model's name and another size, which Fugue lists as "Use it?"; this run only), `--allow-remote NAME` and `--over-budget NAME` (the person's yes to sending pictures to a service, or to going past its monthly budget, for this run only; repeatable). They are Fugue's own flags of `fugue canvas act` (a Fugue with `canvas places` and `--on` there), passed on as they are: Fugue decides what a place can do and says no in its words (`gx10 is not answering, and this workflow runs on it.`, a pod that is not up, models the host lacks, a budget), so the companion holds no placement rule. Without them nothing is sent and Fugue places it as its own window does (Automatic). `fugue canvas places ACTION --json` says where an action can run, with what each place has and costs: that is what a program asks before it offers the choice (the Fugue window's panel does). A `failed` line carries Fugue's `code` when it said no (`provider_unreachable`, `budget_exceeded`, `consent_needed`, ...).
- **Your own workflows** (a Fugue template of your own, which Fugue's panel offers): `run workflow --fugue-action ID --result layer|document|selection --selection required|optional|none --title NAME [--prompt TEXT] [--seed N] [--count N] [--set KEY=VALUE]...`. Fugue works out the result kind and the selection need from the workflow's graph and passes them on; the companion runs it as a row like the others: a `layer` lands as one masked layer (`--count` 2 to 4: one group named NAME), a `document` opens as a new one named NAME, a `selection` becomes PhotoCraft's selection (the whole picture goes over; one result). Each `--set` goes to `fugue canvas act --set` as it is, and Fugue checks it in its own words. A bad `--result` or `--selection`, or a missing flag, is exit code 2. `actions --json` lists a row named `workflow` as the marker that the route is there; a Fugue panel that has no words for it hides it.
- A selection that an action ignores is left alone. A prompt or a seed given to an action that takes none is ignored.
- **One undo.** Fill, Remove and Cutout add one history step. Cutout also hides every layer that was shown (the picture it was cut from is all of them merged), in the same step through a shared `coalesce` key, so the background is gone at once and one undo shows it again; nothing is deleted or rewritten, and two steps are undone and refused, as for Expand. Expand is also one step: the canvas resize and the layer paste share a `coalesce` key, which PhotoCraft joins into one step, and if PhotoCraft ever kept them as two, the companion undoes both and fails rather than leave two steps. One undo restores the size, the layers and the selection. Upscale changes nothing in the original.
- Only a selection bounds the hand-over (the selection plus 256 px); Expand, Upscale and a whole-picture Cutout hand over the whole picture.
- **Create** reads no pixel of the document, so none is sent: Fugue gets a blank canvas (16 x 16 for a new image; the selection's box, or the picture's size, for a layer) and, for a layer made in a selection, the selection's mask cut to its box. `size` is the shape of the picture Fugue makes, Square 1024, Landscape 1216 x 832 or Portrait 832 x 1216 (FLUX.2 Klein 4B, the model of Generative fill); a layer is made to cover the selection's box, what overflows its shape cut from the middle, and the selection's shape is the layer's mask. A new image takes no selection. `result_as` picks Fugue's `create` (a new canvas) or `create-layer`, and what the result is in PhotoCraft. It needs a picture open in PhotoCraft, as every action does.
- **Select by words** (Fugue's `select-words`: GroundingDINO finds it, SAM 2.1 cuts it out) and **Select subject** (`select-subject`: BiRefNet) make **PhotoCraft's own selection**, not a layer: the mask comes back as the active document's selection, soft edges kept, replacing the one there, as one history step ("Load Selection"), so one undo brings back the selection before. No pixel and no layer changes. Then Remove, Fill or any other action runs on just that object. With a selection, Select by words looks only inside it (the area, as in Fugue's own window: draw a rough lasso round the pot you mean and name it); without one, in the whole picture. Select subject takes no area. The whole picture goes over either way, so Fugue's mask is the picture's size and loads as it is (measured on a 1152 × 896 picture: 0.6 s out, 0.6 s back; a fresh Select by words takes Fugue 6 to 10 s on the RTX 3090, a repeat of the same words 1.5 s; Select subject, which runs BiRefNet on the CPU, about 17 s). Fugue writes the mask with `fugue canvas act --selection-out FILE.png` (a Fugue with it). Several things can be named with commas ("the pots, the chair"). Nothing matched is a `failed` line in Fugue's words ("Nothing matched “a giraffe”. Try fewer words.") that ends "Your selection is as it was." Both need Fugue's Segment (words) or Remove Background (subject) pack and models, which `fugue canvas actions` names.
- Cutout needs Fugue's Remove Background pack, installed and trusted (`fugue pack add`). Without it Fugue says so, with the command that installs it, and that is the `failed` reason.
- A refusal (no selection, a missing prompt, an input that is not offered) is a `failed` line in plain words and exit code 1; an unknown action or a malformed `--input` is exit code 2.

`actions --json` prints the rows as a list, for a program that offers them:

```json
[{"name": "expand", "fugue_action": "expand", "selection": "none", "prompt": "optional", "seed": true,
  "inputs": [{"name": "ratio", "choices": ["none", "original", "1:1", "5:4", "4:3", "3:2", "16:9"], "default": "none"},
             {"name": "orientation", "choices": ["landscape", "portrait"], "default": "landscape",
              "only_when": {"input": "ratio", "choices": ["5:4", "4:3", "3:2", "16:9"]}},
             {"name": "side", "choices": ["left", "right", "top", "bottom"], "default": "right",
              "only_when": {"input": "ratio", "choices": ["none"]}},
             {"name": "amount", "choices": ["25%", "50%"], "default": "25%",
              "only_when": {"input": "ratio", "choices": ["none"]}}],
  "result": "grow"}, ...]
```

An input that is a number, not a choice (`repaint_margin`), has `"choices": []`, a `"range": {"min": 0, "max": 50}` and `"default": "0"` (a string, as every default), and `"advanced": true` when a program should show it apart from the everyday inputs (the Fugue panel puts it under an Advanced fold). A program that does not know `range` sees an input with no choices and can leave it out; the companion then uses the default.

An input can carry more, as data: `method` has `"fugue_actions": {"fast": "upscale", "best": "upscale-best-detail"}` (the Fugue action each choice runs; the row's `fugue_action` is the default choice's), and `scale` has `"depends_on": {"input": "method", "choices": {"fast": ["2x", "4x"], "best": ["2x", "3x"]}}` (its own `choices` are the default method's, so a program that ignores `depends_on` still sends a valid one). `best` is SeedVR2 through Fugue's Restore Image, refused above about 16.8 megapixels of result; `fast` is Real-ESRGAN.

An input can say that it only matters while another has certain values: `orientation` has `"only_when": {"input": "ratio", "choices": ["5:4", "4:3", "3:2", "16:9"]}`, `side` and `amount` the choice `none`. Outside them the companion sends nothing to Fugue for it (`ratio` none is `--expand SIDE --percent N`, a shape is `--ratio R [--orientation O]`, the same on both sides, 16 px at most off the shape), and a program shows no row for it. A program that ignores `only_when` shows more rows than are used and still sends valid values.

An input can also say what the result is: `result_as` has `"results": {"image": "document", "layer": "layer"}`; the row's `result` is the default choice's. A `document` result of `--count N` is N documents, `done` then has `"documents": [NAME, ...]` (and `document` is the first), and there is nothing to pick from.

`result` is `layer`, `grow`, `document` or `selection`. `run ACTION --json` sends the events below; its `done` line is `{"event": "done", "layer": NAME or null, "document": NAME or null, "seconds": {...}}`, and for a `selection` result `layer` and `document` are null and the line has `"selection": true`.

Only the active document's picture area around the selection crosses over, so a 12 MP picture costs about 3 s over Fugue's own run. Each job makes a canvas in Fugue's own canvas store (two for Upscale, which makes a canvas of its own) and removes it again with `fugue canvas rm` when the job ends, however it ends. A Fugue older than that command keeps them (the companion says so once on stderr), and they can be deleted from Fugue's window.

## Variations

`fill --prompt TEXT --count 3` makes three variations with one Fugue job (`fugue canvas act --count 3`: three runs of the same selection, one after the other on the GPU) and lands them as **one group** of masked layers named after the action, "Generative Fill", in **one history step**: one undo removes all three. Variation 1 is shown and the others are hidden. Each layer is named by Fugue, "Fill 1 (2 of 3)".

`create --input result_as=layer --count N` does the same with a group named "Create", in the selection's box. `create --count N` as a new image (the default) opens N documents of their own, "… (1 of N)" and so on, the first in front: there is nothing to pick from, and no job to keep.

- **Seeds.** Fugue gives each variation its own: with `--seed 7` they are 7, 8, 9; without, each is random. The seeds are in the `done` line.
- **`pick JOB N`** shows variation N and hides the others, and selects its layer. The visibility edits carry the job's history-step key, which PhotoCraft joins to the job's own step, so a pick adds no history (measured on PhotoCraft 0.24.0-rc.2: history stays `Open, ..., Duplicate Layer` through any number of picks). PhotoCraft forgets the key when the person undoes or redoes in between: the next pick then adds one `Layer Visibility` step, which later picks join, and the job's record follows the history. `discard` and `keep` undo every step the job and its picks took, so one command still takes it all back.
- **`keep JOB N`** keeps only variation N, as if the job had made one: the job is undone and that variation lands as one plain masked layer in one step, named without the "(n of N)". **`keep JOB all`** (the default without N) leaves the group as it is and ends the job.
- **`discard JOB`** undoes the job.
- All three work **only while the document is as the job left it**: the document the job ran on is the active one, its history is exactly as the job (and its picks) left it, and the group and its layers are all still there. Anything else is refused in words (code `moved`) and nothing is changed: the person's own undo and layers still work. A click on a layer does not count as a change (it is not a history step); a brush stroke, a visibility change PhotoCraft records, or any other edit does. A `keep` or `discard` that cannot take the document back to where the job began redoes what it undid and refuses.
- The job is **kept for a day** (or until it is ended): a small record in `$XDG_RUNTIME_DIR/fugue-photocraft/jobs/JOB.json`, and in `$XDG_CACHE_HOME/fugue-photocraft/variations/JOB/` Fugue's result (`result.psd`, which `keep N` lands from) and a picture of each variation (`preview-N.png`, 320 px wide, the picture as it is with only that variation shown). `keep` and `discard` clear them at once; the next job with variations clears any that are a day old.
- Text mode prints a sentence with the job's name and the commands. `pick`, `keep` and `discard` take `--json`: one line, `{"event": "picked", "job": JOB, "visible": 2}`, `{"event": "kept", "job": JOB, "kept": [2], "layer": "Fill 1"}` (`kept` is `[1, 2, 3]` and `layer` the group's name for `all`), `{"event": "discarded", "job": JOB}`, or exit 1 and `{"event": "failed", "reason": "plain words", "code": CODE}` with `code` one of `unknown_job` (ended, too old, or not a job name), `moved`, `bad_index` or `failed`.

## JSON interface

`status`, `launch`, `actions`, `run` and `fill` take `--json`, for a program (the Fugue window's PhotoCraft panel) that runs this command and reads its stdout. With `--json` stdout carries JSON and nothing else; what a person would read stays on stderr. Without it nothing changes.

`status --json` prints one object and exits 0 whether or not PhotoCraft is there. It makes one connection and one `document.inspect` call (0.13 s for the whole command against a real PhotoCraft, Python's start included), so it can be polled once a second. A PhotoCraft that does not answer within 3 s counts as not connected.

```json
{"connected": true, "version": "0.23.1", "document": {"name": "nook.jpg", "width": 1024, "height": 768},
 "selection": {"x": 520, "y": 240, "width": 200, "height": 330}, "reason": null, "code": null,
 "binary": {"path": "/home/me/Applications/photocraft-0.24.2-linux-x86_64.AppImage", "source": "desktop_entry"}}
```

- `reason` is plain words whenever there is something to fix, else `null`: no PhotoCraft to reach, PhotoCraft gone, an unsupported version (`connected` is false and `version` still names it), no document open, or no selection (`connected` is true, `selection` is `null`).
- `code` is the stable form of `reason`, for a program: `null` when connected with a document and a selection, else one of `not_launched` (no PhotoCraft to reach: no agent link and not started by `launch`), `agent_link_off` (a PhotoCraft is running but is not letting programs in; the `reason` says how to), `not_answering` (gone, or no answer in 3 s), `unsupported_version`, `no_document`, `no_selection`, `refused` (PhotoCraft refused the document call, or answered in a way this companion cannot read). Match on `code`, never on the words of `reason`, which may change.
- `binary` is the PhotoCraft `launch` would start: its `path` and `source` (`PHOTOCRAFT_BIN`, `desktop_entry` or `PATH`), or `null` when there is none. It is not the running one's version (that is `version`), and is not run to ask.
- `document` and `selection` are `null` until there is one. Without `--json`, `status` prints the same as a sentence.

`launch --json` prints `{"pid": 1234, "port": 41375, "binary": {"path": "...", "source": "desktop_entry"}}`, or `{"error": "plain words"}` and exits 1.

`run ACTION ... --json` (and `fill --prompt TEXT [--seed N] --json`) prints one JSON object per line, flushed as each happens:

```json
{"event": "state", "state": "handing_out"}
{"event": "state", "state": "generating"}
{"event": "progress", "step": 2, "of": 4, "preview": "/home/me/.cache/fugue-photocraft/exchange/fp-fill-3fa9c1-preview-2.png"}
{"event": "state", "state": "handing_back"}
{"event": "done", "layer": "a tall potted fern", "document": null, "seconds": {"out": 0.7, "fugue": 9.4, "back": 0.5}}
```

- `state` is `handing_out`, `generating` or `handing_back`, one line at each change of the job's state.
- `progress` comes for each preview frame of the sampling. Fugue says only "preview frame", so `step` is the frame's number, and `of` is the number of frames expected, worked out from how far Fugue says the sampler is (frame 1 at 25% makes 4). `of` is `null` when Fugue did not say. `preview` is a copy of the frame in the exchange folder, a file of its own that never changes under the reader; `null` when the frame could not be found. The copies are deleted when the job ends, so read a frame when its line arrives.
- **With `--count N` (N above 1)** the sampling lines say which variation they are for: `{"event": "progress", "variation": 2, "variations": 3, "step": 1, "of": 4, "preview": ...}` (`step` and `of` count the frames of that variation; the frame copies are named after the variation, and a reader that only wants the newest picture takes each line's `preview`). The `done` line gains the job and the variations, and its `layer` is the group's name:

  ```json
  {"event": "done", "layer": "Generative Fill", "document": null, "seconds": {"out": 0.7, "fugue": 31.2, "back": 0.9},
   "job": "3fa9c1", "visible": 1,
   "variations": [{"index": 1, "layer": "Fill 1 (1 of 3)", "preview": "/home/me/.cache/fugue-photocraft/variations/3fa9c1/preview-1.png", "seed": 7},
                  {"index": 2, "layer": "Fill 1 (2 of 3)", "preview": ".../preview-2.png", "seed": 8},
                  {"index": 3, "layer": "Fill 1 (3 of 3)", "preview": ".../preview-3.png", "seed": 9}]}
  ```

  `job` is what `pick`, `keep` and `discard` take; `visible` is the shown variation (1). A `preview` is `null` for a picture Fugue could not make. With no count, or a count of 1, the lines are exactly as above, with no `job`, `visible` or `variations`.
- Exactly one line ends the job: `done` (with the pasted layer's or the new document's name and the seconds each part took), `failed` (`reason` in plain words, its first sentence the whole story; `saved_to` is where Fugue's result was kept when it was ready but could not be pasted, else `null`; `code` is `not_pasted` in that case (the picture was closed, another is active, or it changed size: Fugue finished, so this is not a run that failed), Fugue's code when Fugue said no, such as `provider_unreachable` or `budget_exceeded`, else `null`), or `cancelled`. A `run` that cannot start at all (PhotoCraft not launched, no Fugue) gives just `failed`.
- Exit codes are the same as without `--json`: 0, 1, 2 for bad arguments (nothing is printed to stdout then), 130 cancelled. SIGINT or SIGTERM cancels.

## Doors

`fugue-photocraft doors --json` puts Fugue's rows in PhotoCraft's **Filter > Plug-ins**: Fugue…, Fugue Remove, Fugue Select Subject, Fugue Upscale and Fugue Remove Background. Fugue runs it while its PhotoCraft panel has been opened. Each row is a WebAssembly filter that changes no pixel (`doors.py` writes the module, 376 bytes, no imports), installed again on every connection, because PhotoCraft keeps plug-ins only while it runs. It prints one line per event:

```json
{"event": "ready", "doors": ["panel", "remove", "select-subject", "upscale", "cutout"]}
{"event": "door", "door": "remove", "document": "0:photo.jpg"}
{"event": "lost", "message": "..."}
```

A pick leaves a history step named after the row. The command looks at the active document every 250 ms (one `session.inspect`; `document.inspect` only when the document changed), undoes that step, and prints `door` with the document it was picked in (`INDEX:NAME`, its tab and name), so one undo still undoes what Fugue then does. `run ACTION --document INDEX:NAME` refuses, with code `document_changed`, when that document is no longer the active one. Only a door step recorded between two looks at the same active document, with nothing to redo before or after, starts anything:

- A door step that was already there (picked while nothing listened, or left by a crash), brought back by Undo, or on top of a tab switched to, starts nothing.
- The undone door step stays as the one thing to redo, a no-op. Since a Redo of it and a second pick of the same row look the same, a pick made while there is something to redo starts nothing, leaves its step, and asks in a notice for the pick again ("Pick Fugue Remove again to start it").
- The step goes with one `edit.undo`, never `history.deleteState`, which also drops every later step. If the undo took anything but the door step (a step the person made, or another document after a tab switch), `edit.redo` puts it back and the pick starts nothing.

A line `{"notice": {"title": "Fugue: Remove done", "tone": "good"}}` on its input becomes a PhotoCraft notice that hides itself after a few seconds (title only: PhotoCraft 0.24.3 draws a notice's other lines too pale to read). When its input ends, or on SIGTERM, it removes the rows and exits 0.

Limits: PhotoCraft greys the rows unless a pixel layer is active, a pick marks the document as changed, and on a large layer the empty filter itself takes up to a second before the pick is seen. Checked on PhotoCraft 0.24.3.

## How it works

`ACTIONS` (src/fugue_photocraft/actions.py) is the table above: one row per action, with what it needs, its inputs, whether it takes a count (`count_max`) and the `fugue canvas act` arguments they become. A new action is a new row. What a result becomes in PhotoCraft is one handler per `result` kind (`results.py`: `layer`, `grow`, `document`, `selection`). A job is a state machine (`job.py`): idle, handing out, generating, handing back, done, failed, cancelled; the JSON `state` lines are its transitions. `variations.py` keeps a job's record and does `pick`, `keep` and `discard` on it. The group is made in the scratch document that holds Fugue's result, not in the person's, so the hand-back is the same one `layer.copyToDocument` as for a single layer. `previews.py` turns Fugue's "preview frame" lines into the progress lines: it finds the run among `fugue runs list`, reads `fugue runs events <run>` for the frame's file and the sampler's progress, and copies the file. The crop (`crop.py`) is the selection grown by 256 px, the largest context Fugue itself uses, so Fugue sees the same area it would in the whole picture and the fill is the same.

## Develop

```sh
uv run ruff check && uv run pytest        # a fake PhotoCraft and a fake Fugue, no GPU, a few seconds
```

## Credit

The way pictures and selections cross PhotoCraft's control channel follows [OpenFill](https://github.com/beckettharriman/openfill) (Apache-2.0). See NOTICE.
