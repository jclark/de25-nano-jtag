# Investigate Agilex 5 JTAG configuration using Jam STAPL

Work in `de25-nano-jtag`. Use Quartus-generated ASCII Jam STAPL files
(`.jam`) to investigate the programming algorithm, then record
the findings in [EVIDENCE.md](EVIDENCE.md). The aim is to distinguish
general Agilex programming behaviour from SoC and boot-order differences
before proposing changes to openFPGALoader (OFL).

## Work offline

No DE25-Nano is needed. Do not access USB, serial, the board or a live
JTAG server. Use local file generation and analysis. If you need to
observe Quartus interacting with a device, use the isolated simulator
described below. Keep generated files, logs and images in a fresh
directory under the ignored `work/` directory. Keep private data and
generated vendor code out of the documentation. Leave the loaders and
the OFL checkout unchanged.

## Establish what Quartus can generate

1. Read [protocol sections 5–7](PROTOCOL.md#5-de25-nano-chain) and the
   [Quartus simulation and native boot results](EVIDENCE.md). Compare
   [the device model](python/sim/peer.py), [the mailbox code](agilex.c),
   [the transfer loop](hps_boot.c) and the Agilex functions in
   `../openFPGALoader/src/altera.cpp`. Record the revisions used.
2. Check the installed Quartus Pro 26.3 tools under
   `~/altera/26.3/quartus/bin/`, their local help and Altera's
   [JTAG configuration notes](https://docs.altera.com/r/docs/813773/26.3/device-configuration-user-guide-agilex-5-fpgas-and-socs/jtag-implementation-considerations).
   Determine which input formats and boot orders support ASCII JAM
   generation. A compiled `.jbc` is a different output format.
3. Generate examples for as many of the following cases as possible.
   Verify the target part, boot order and payload of each example.
   Prefer comparisons where only one variable changes.

   - **HPS-first** on A5EB013B. Start with `v0.5.hps.rbf`. If a SOF and
     SPL are needed, see [build-previous](build-previous) for the local
     baseline SOF path and how the SPL is supplied. A locally rebuilt
     example can differ from the release image.
   - **FPGA-first** on the same part. See the factory image section of
     EVIDENCE.md and the archived readback in
     `../de25-nano-notes/factory/factory-readback.bin.xz`.
   - **FPGA-only** on a part without an HPS, ideally the AXE5000's
     A5EC008B, if a suitable design is available. A phase 2 core RBF
     for an SoC is a different case.

Record exact working commands and any limitations. If a case cannot
be generated, explain why and continue with the others. Do not infer
HPS-first support from a successful FPGA-only conversion.

## Trace the algorithm

Follow the configuration action through its procedures, loops, tests
and error exits. Summarize the relevant scans in transmission order.
Separate register width from chain bypass bits and adapter padding.
Use the following questions to guide the investigation.

- What do the two IR `0x017` reads and the initial command pair
  `0x300000000`, `0x200000000` accomplish? Which replies are required,
  tested or discarded? The model gives no reply to the pair. The board
  returned raw `3` and OFL waits for a match.
- How does JAM handle pending replies, the SYNC token, valid and final
  bits, masks, and rejection of command 5? Does the response instruction
  stay selected while polling? How does it handle a changing chain,
  if at all? Distinguish elapsed time, poll counts and idle clocks.
- What does the first IR `0x208` scan shift and check? OFL sends 34 bits
  initially and 37 thereafter. Quartus used 37 on the single-TAP model.
  How are busy, errors, partial acceptance, lack of progress and block
  sizing handled? Where does the extra bit after each block come from?
- Which CONFIG_STATUS words and flags decide success? Compare the
  recorded HPS-first success with CONFIG, CONF_DONE set and INIT_DONE
  clear against the FPGA-first criteria. Look for retries, diagnostics
  and cleanup on failure. Distinguish a status retry from a new load.

## Check and document the results

For ambiguous branches, use the existing traces or vary one simulated
reply at a time. [python/sim/isolated](python/sim/isolated) runs Quartus with private
loopback and no USB devices. For example, from the repository root run
`python/sim/isolated /sim/series dual single static short once`. This exercises
the native Quartus programmer with an RBF. It does **not** execute JAM.
The model drops Arm on reset after the reply in dual mode. Hardware may
lose Arm while command 5 is still pending.

Add a dated JAM investigation to [EVIDENCE.md](EVIDENCE.md).
Include a compact comparison of generated JAM, Quartus observations,
board measurements and the two loaders where they differ. Cite the
generated procedure names or line ranges and identify the inputs so
another developer can reproduce the findings. Update sections 5–7 of
[PROTOCOL.md](PROTOCOL.md) with established protocol details. Preserve
the original observations in the log.

Separate what the generated algorithm does from what hardware requires.
A wait in one implementation does not establish a minimum delay. A
successful simulation does not establish an SPL boot. Leave unresolved
questions explicit. Finish with a short summary of what this changes
for OFL, separating general fixes from SoC-specific work and any points
that would require a future hardware test.
