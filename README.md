# fugue-photocraft

Use [Fugue](https://github.com/bmaltais/fugue) from inside [PhotoCraft](https://github.com/storytold/photocraft): select an area, give a prompt, and the result comes back as one masked layer that one undo removes.

The companion talks to PhotoCraft over its local control channel (`photocraft --control`) and to Fugue through its command line (`fugue canvas act`). Nothing runs inside PhotoCraft itself: its own plug-ins are sandboxed WebAssembly filters with no network or file access.

Status: the core and the command line work; a panel beside PhotoCraft comes next (bmaltais/fugue#847). Supports PhotoCraft 0.23.x on Linux.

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

## How it works

`ACTIONS` (src/fugue_photocraft/actions.py) is a table from an action name to what it needs and its `fugue canvas act` id; only `fill` (`generative-fill`) is in it so far. A job is a state machine (`job.py`): idle, handing out, generating, handing back, done, failed, cancelled. The crop (`crop.py`) is the selection grown by 256 px, the largest context Fugue itself uses, so Fugue sees the same area it would in the whole picture and the fill is the same.

## Develop

```sh
uv run ruff check && uv run pytest        # a fake PhotoCraft and a fake Fugue, no GPU, a few seconds
```

## Credit

The way pictures and selections cross PhotoCraft's control channel follows [OpenFill](https://github.com/beckettharriman/openfill) (Apache-2.0). See NOTICE.
