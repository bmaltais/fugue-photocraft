# fugue-photocraft

Use [Fugue](https://github.com/bmaltais/fugue) from inside [PhotoCraft](https://github.com/storytold/photocraft): select an area, give a prompt, and the result comes back as one masked layer that one undo removes.

The companion talks to PhotoCraft over its local control channel (`photocraft --control`) and to Fugue through its command line (`fugue canvas act`). Nothing runs inside PhotoCraft itself: its own plug-ins are sandboxed WebAssembly filters with no network or file access.

Status: the core and the command line work, and `--json` gives a panel in Fugue everything it needs (bmaltais/fugue#847). Supports PhotoCraft 0.23.x on Linux.

## Use

You need Python 3.13 or newer (standard library only), [uv](https://docs.astral.sh/uv/), PhotoCraft 0.23 and Fugue with its fill models (`fugue model get generative-fill`).

```sh
uv sync                                   # once, in this folder
uv run fugue-photocraft launch            # starts PhotoCraft with its control channel on
# in PhotoCraft: open a picture and select an area (any selection tool)
uv run fugue-photocraft fill --prompt "a tall potted fern" [--seed 7]
```

`fill` takes the active document's selection, hands the area and its surroundings to Fugue, and pastes Fugue's fill back as one new layer with a layer mask, exactly where it belongs. One undo (Ctrl+Z) removes it. Your layers are never touched.

- `launch [-- PHOTOCRAFT ARGS]` starts PhotoCraft on a free loopback port with a private token file (`$XDG_RUNTIME_DIR/fugue-photocraft/`, mode 0600) and an exchange folder (`$XDG_CACHE_HOME/fugue-photocraft/exchange`) as its only automation folders, and records them for `fill`. Anything after `--` goes to PhotoCraft (a picture to open, `--safe-gpu`). If PhotoCraft is already running it will not open the control port: close it first.
- `fill` works on a rectangle, an ellipse, a lasso or any other selection. It uses your Fugue as it is: `fugue` on `PATH`, or the one in `FUGUE_BIN`, with your own Fugue home. `PHOTOCRAFT_BIN` names a PhotoCraft that is not on `PATH`.
- Ctrl+C cancels Fugue's run and leaves the document as it was.
- If you switch documents, or edit the document, while Fugue works, nothing is pasted. The result is kept as a PSD in `$XDG_CACHE_HOME/fugue-photocraft/results/` and the command says where and exits non-zero.
- Fugue's own errors (a missing model, no helper) are shown in Fugue's words.
- Exit codes: 0 done, 1 failed or refused, 2 bad arguments, 130 cancelled.

Only the active document's picture area around the selection crosses over, so a 12 MP picture costs about 3 s over Fugue's own run. Each fill makes one canvas in Fugue's own canvas store and removes it again with `fugue canvas rm` when the fill ends, however it ends. A Fugue older than that command keeps them (the companion says so once on stderr), and they can be deleted from Fugue's window.

## JSON interface

`status`, `launch` and `fill` take `--json`, for a program (the Fugue window's PhotoCraft panel) that runs this command and reads its stdout. With `--json` stdout carries JSON and nothing else; what a person would read stays on stderr. Without it nothing changes.

`status --json` prints one object and exits 0 whether or not PhotoCraft is there. It makes one connection and one `document.inspect` call (0.13 s for the whole command against a real PhotoCraft, Python's start included), so it can be polled once a second. A PhotoCraft that does not answer within 3 s counts as not connected.

```json
{"connected": true, "version": "0.23.1", "document": {"name": "nook.jpg", "width": 1024, "height": 768},
 "selection": {"x": 520, "y": 240, "width": 200, "height": 330}, "reason": null, "code": null}
```

- `reason` is plain words whenever there is something to fix, else `null`: not launched by us, PhotoCraft gone, an unsupported version (`connected` is false and `version` still names it), no document open, or no selection (`connected` is true, `selection` is `null`).
- `code` is the stable form of `reason`, for a program: `null` when connected with a document and a selection, else one of `not_launched` (not started by `launch`), `not_answering` (gone, or no answer in 3 s), `unsupported_version`, `no_document`, `no_selection`, `refused` (PhotoCraft refused the document call, or answered in a way this companion cannot read). Match on `code`, never on the words of `reason`, which may change.
- `document` and `selection` are `null` until there is one. Without `--json`, `status` prints the same as a sentence.

`launch --json` prints `{"pid": 1234, "port": 41375}`, or `{"error": "plain words"}` and exits 1.

`fill --prompt TEXT [--seed N] --json` prints one JSON object per line, flushed as each happens:

```json
{"event": "state", "state": "handing_out"}
{"event": "state", "state": "generating"}
{"event": "progress", "step": 2, "of": 4, "preview": "/home/me/.cache/fugue-photocraft/exchange/fp-fill-3fa9c1-preview-2.png"}
{"event": "state", "state": "handing_back"}
{"event": "done", "layer": "a tall potted fern", "seconds": {"out": 0.7, "fugue": 9.4, "back": 0.5}}
```

- `state` is `handing_out`, `generating` or `handing_back`, one line at each change of the job's state.
- `progress` comes for each preview frame of the sampling. Fugue says only "preview frame", so `step` is the frame's number, and `of` is the number of frames expected, worked out from how far Fugue says the sampler is (frame 1 at 25% makes 4). `of` is `null` when Fugue did not say. `preview` is a copy of the frame in the exchange folder, a file of its own that never changes under the reader; `null` when the frame could not be found. The copies are deleted when the job ends, so read a frame when its line arrives.
- Exactly one line ends the job: `done` (with the pasted layer's name and the seconds each part took), `failed` (`reason` in plain words; `saved_to` is where Fugue's result was kept when the document changed under the job, else `null`), or `cancelled`. A `fill` that cannot start at all (PhotoCraft not launched, no Fugue) gives just `failed`.
- Exit codes are the same as without `--json`: 0, 1, 2 for bad arguments (nothing is printed to stdout then), 130 cancelled. SIGINT or SIGTERM cancels.

## How it works

`ACTIONS` (src/fugue_photocraft/actions.py) is a table from an action name to what it needs and its `fugue canvas act` id; only `fill` (`generative-fill`) is in it so far. A job is a state machine (`job.py`): idle, handing out, generating, handing back, done, failed, cancelled; the JSON `state` lines are its transitions. `previews.py` turns Fugue's "preview frame" lines into the progress lines: it finds the run among `fugue runs list`, reads `fugue runs events <run>` for the frame's file and the sampler's progress, and copies the file. The crop (`crop.py`) is the selection grown by 256 px, the largest context Fugue itself uses, so Fugue sees the same area it would in the whole picture and the fill is the same.

## Develop

```sh
uv run ruff check && uv run pytest        # a fake PhotoCraft and a fake Fugue, no GPU, a few seconds
```

## Credit

The way pictures and selections cross PhotoCraft's control channel follows [OpenFill](https://github.com/beckettharriman/openfill) (Apache-2.0). See NOTICE.
