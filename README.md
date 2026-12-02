# fugue-photocraft

Use [Fugue](https://github.com/bmaltais/fugue) from inside [PhotoCraft](https://github.com/storytold/photocraft): select an area, type a prompt, press Enter, and the result comes back as one masked layer that one undo removes.

The companion talks to PhotoCraft over its local control channel (`photocraft --control`) and to Fugue through its command line (`fugue canvas act`). Nothing runs inside PhotoCraft itself: its own plug-ins are sandboxed WebAssembly filters with no network or file access.

Status: being built (bmaltais/fugue#847). Supports PhotoCraft 0.23.

## Credit

The way pictures and selections cross PhotoCraft's control channel follows [OpenFill](https://github.com/beckettharriman/openfill) (Apache-2.0). See NOTICE.
