# Working on de25-nano-jtag

This repository implements volatile JTAG boot on the Terasic DE25-Nano.
Read [README.md](README.md) first. If a local `HANDOFF.md` exists, read
it for current work and board state. Check `git status` and the relevant
diffs before editing. Preserve work already in the checkout.

## Where to write

| File | What belongs there |
|---|---|
| [README.md](README.md) | What the tool does, supported inputs, build and use, precautions and a short summary of hardware coverage. |
| [PROTOCOL.md](PROTOCOL.md) | A reference for implementing the protocol. Describe the wire format, ordering, state changes, checks and error handling. Identify loader choices such as timeout values and flag unknown semantics. |
| [EVIDENCE.md](EVIDENCE.md) | Investigation history. Put dated experiments, capture references, measurements, JAM and Quartus comparisons, failed attempts, reproductions and unresolved hypotheses here. |
| [RECOVERY.md](RECOVERY.md) | Procedures for recovering a board or selecting an earlier kernel or U-Boot. |
| `HANDOFF.md` | Local, ignored session notes. Keep current state, outstanding work and local setup here. Link to durable documentation instead of copying it. |

For example, put “keep IR 202 selected while polling command 5” in
the protocol. Put “the reply arrived on poll 2,232” and the recording
that shows it in the log. When an experiment changes our understanding,
update the relevant protocol section in place and link to the evidence.
Keep dates, run transcripts and investigation narratives out of the
reference. Distinguish hardware observations, simulations and inferences.

`JAM.md` is the original investigation brief. Its results are in
[EVIDENCE.md](EVIDENCE.md#jam-investigation-26-december-2026).
[OFL-ISSUE.md](OFL-ISSUE.md) is a draft for openFPGALoader. Keep
private board details out of upstream work. Posting or pushing requires
the owner's explicit request.

## Code and tests

* The standalone C program is in the repository root. The
  [protocol stack](PROTOCOL.md#protocol-stack) maps each layer to its
  C and Python implementation. `tests/fake_usb.c` is linked only into
  the offline test executable.
* `python/` contains the reference implementation and tools. Its CLI
  is `python/de25-nano-jtag.py`. Keep shared protocol behavior consistent.
  Python boots HPS-first RBFs. C also handles FPGA-first and converts flash layouts.
* `python/sim/` contains the TAP and cable models, native harness and replay
  code. Keep client-specific behavior selectable. Put tests for both
  implementations in `python/tests/`.
  Use synthetic fixtures so the suite works without private files.
* `python/capture.py` records live USB and serial traffic. `python/decode.py` reads
  saved captures offline. Keep raw recordings under a private directory
  in `/var/tmp/de25-nano-jtag/`. Use ignored `work/` for generated
  images, vendor output and scratch files, and `build/` for binaries.
  Keep large files out of `/tmp` and generated artifacts out of Git.

Run `make check` after code changes. It builds both C executables and
uses uv to run Ruff, ty and pytest with the dependencies locked in
`python/uv.lock`. Run them separately with `make lint`, `make typecheck`
and `make test`. Use `make format` to format the Python code.

For a protocol change, test the outgoing scans as well as the result.
Use `uv run --directory python -m sim.native` for simulated C operations
(paths are relative to `python/`), `python/de25-nano-jtag.py boot --simulate`
for Python and `python/sim/isolated` for
Quartus simulation. See [replay instructions](EVIDENCE.md#native-driver-replay)
when the private recordings are available. A simulated transfer cannot
establish that SPL ran on a board.

## Live hardware

The real `scan`, `status` and `boot` commands all access hardware.
Check the live-session instructions in the local handoff and the board
rules in `../de25-nano-debian/AGENTS.md` and `flash-jtag.md`. Obtain
explicit authorization for each JTAG operation and each halt or restart.
Past sessions confer no permission. Give advance notice if physical
recovery might be needed. Ask any necessary questions in plain text.

Identify the cable and board. Check for pending SD flash updates and
verify image compatibility. Record the UART and stop Linux cleanly before
loading. Use a trusted RBF for volatile Quartus programming. Giving
Quartus a JIC can write flash. Check the console before any retry, even
when the loader reports failure. Release the serial port and restore
temporary USB permissions when finished.
