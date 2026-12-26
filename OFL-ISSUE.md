# DE25-Nano support and Agilex 5 HPS-first boot over JTAG

I've made heavy use of AI in this work, including the protocol investigation,
implementation, tests and writing this issue.

I'd like to get JTAG boot working in openFPGALoader on the Terasic
DE25-Nano. Would you be interested in a contribution?

I have a [standalone implementation](https://github.com/jclark/de25-nano-jtag)
that can boot the board without writing QSPI. The PC sends an HPS-first
RBF over the onboard USB-Blaster III. On my board, U-Boot SPL started,
initialized DDR and loaded U-Boot from SD, and I was able to boot Debian.
With Terasic's FPGA-first factory image I got as far as the U-Boot
prompt, where I stopped autoboot.

Your Agilex code and [cramt's board patch](https://github.com/cramt/agilex5-re/blob/8a740ca/tools/board/openfpgaloader-a5eb013b.patch)
were helpful starting points. I've written up [the protocol](https://github.com/jclark/de25-nano-jtag/blob/main/PROTOCOL.md)
and [the evidence for it](https://github.com/jclark/de25-nano-jtag/blob/main/EVIDENCE.md).
Three observations seem particularly relevant to the existing Agilex code.

- The Arm debug port can disappear while waiting for the reply to SDM
  command 5. Keeping the response instruction selected while polling and
  rescanning the chain afterwards worked reliably here.
- In one capture the reply arrived on poll 2,232. The poll rate depends
  on USB batching, so an elapsed-time limit seems useful.
- In a successful HPS-first boot, CONFIG_STATUS reported CONFIG with
  CONF_DONE set and INIT_DONE clear. The fabric was configured later by
  U-Boot.

My inclination is to use the existing volatile RBF programming interface.
I could start with a small PR for the adapter, device IDs and board
definition, then work on the shared Agilex code separately. Do you have
any preferences about how to structure the code or split up the PRs?
Is there any work in progress I should coordinate with?

If you'd prefer to implement this yourself using my code and notes as a
starting point, that's fine too. I'm happy to offer the code under a
different licence if that helps, and I can test changes on the board.
