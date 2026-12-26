#!/usr/bin/env python3
"""Inspect or temporarily configure the HPS on a Terasic DE25-Nano."""

import argparse
import sys
from pathlib import Path

from de25_jtag import NAMES, Cable, scan, status
from hps_boot import DEFAULT_MHZ, boot, check_image


def show_status(words: list[int]) -> None:
    _, state, version, _, flags, _, _ = words
    print("CONFIG_STATUS", " ".join(f"{word:08X}" for word in words))
    print(f"State {'IDLE' if state == 0 else hex(state)}, version {version:08X}")
    print(f"CONF_DONE={flags & 1} INIT_DONE={flags >> 1 & 1} SEU_ERROR={flags >> 3 & 1}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    target = argparse.ArgumentParser(add_help=False)
    target.add_argument("--serial", help="select by USB serial number")
    commands.add_parser("scan", parents=[target], help="read the JTAG device IDs")
    commands.add_parser("status", parents=[target], help="read SDM configuration status")
    load = commands.add_parser(
        "boot",
        parents=[target],
        help="experimental HPS load, interrupts the CPU",
        description="Experimental volatile load. Stop Linux cleanly first. "
        "A failed load may require physical recovery.",
    )
    load.add_argument("image", type=Path, metavar="FILE.hps.rbf")
    load.add_argument(
        "--mhz",
        type=int,
        choices=(1, 15),
        default=DEFAULT_MHZ,
        help="JTAG transfer clock in MHz after discovery (default %(default)s)",
    )
    load.add_argument(
        "--simulate", action="store_true", help="use an in-memory model only, without USB access"
    )
    args = parser.parse_args()
    if args.command == "boot":
        if args.simulate and args.serial:
            parser.error("--simulate cannot target a physical cable")
        if not args.image.is_file() or args.image.stat().st_size > 16 * 1024 * 1024:
            parser.error("expected a regular HPS RBF of at most 16 MiB")
        image = args.image.read_bytes()
        check_image(image)
        if args.simulate:
            from sim.cable import SimCable

            print("Simulation only. No hardware access.")
            cable = SimCable(image)
            result = boot(cable, image, mhz=args.mhz)
            if cable.chip.offset != len(image):
                raise ValueError("simulation ended before all data arrived")
            print(f"Model accepted {len(image)} bytes. Status supplied by model.")
            show_status(result)
            return
    cable = Cable()
    with cable.claim(args.serial) as name:
        print(f"DE25-Nano {name}", flush=True)
        if args.command == "scan":
            for index, code in enumerate(scan(cable), 1):
                print(f"  {index}  {code:08X}  {NAMES[code]}")
        elif args.command == "status":
            show_status(status(cable))
        else:
            show_status(boot(cable, image, mhz=args.mhz))
            print("Image transferred. Verify SPL and DDR on the serial console.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"de25-nano-jtag: {error}")
