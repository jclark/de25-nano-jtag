#include "common.h"
#include "usb.h"
#include "mpsse.h"
#include "jtag.h"
#include "chain.h"
#include "agilex.h"
#include "hps_boot.h"

#include <getopt.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>

enum command { SCAN, STATUS, BOOT, INSPECT, EXTRACT };

static volatile sig_atomic_t interrupted;

static void stop(int signo)
{
    interrupted = signo;
}

static void usage(FILE *out)
{
    fputs("Usage: de25-nano-jtag scan   [--serial SERIAL]\n"
          "       de25-nano-jtag status [--serial SERIAL]\n"
          "       de25-nano-jtag boot   [--serial SERIAL] [--mhz 1|15] INPUT\n"
          "       de25-nano-jtag inspect INPUT\n"
          "       de25-nano-jtag extract INPUT OUTPUT.rbf\n"
          "INPUT is an HPS-first or FPGA-first RBF, RPD, raw flash dump or JIC.\n"
          "Use - to read stdin. Inspect and extract are offline. Extract creates a new file.\n"
          "Boot transfers the image at 15 MHz by default. Use --mhz 1 for 1 MHz.\n"
          "Boot interrupts the CPU. Stop Linux cleanly first. Physical recovery\n"
          "may be required if the transfer fails. Boot never writes flash.\n", out);
}

static void show_status(const struct config_status *status)
{
    const uint32_t *w = status->words;
    printf("CONFIG_STATUS");
    for (size_t i = 0; i < COUNT(status->words); ++i)
        printf(" %08X", w[i]);
    if (w[1])
        printf("\nState %#x", w[1]);
    else
        printf("\nState IDLE");
    printf(", version %08X\nCONF_DONE=%u INIT_DONE=%u SEU_ERROR=%u\n",
           w[2], w[4] & 1, w[4] >> 1 & 1, w[4] >> 3 & 1);
}

static int run(struct chain *c, enum command command, const struct image *image, unsigned mhz)
{
    TRY(chain_probe(c, 0));
    if (command == SCAN) {
        if (c->arm)
            printf("1  %08X  ARM CoreSight SOC-600\n", ARM_ID);
        printf("%d  %08X  Agilex 5\n", 1 + c->arm, FPGA_ID);
        return 0;
    }
    struct config_status status;
    if (command == STATUS)
        TRY(agilex_status(c, &status));
    else
        TRY(hps_boot(c, image, mhz, &status));
    show_status(&status);
    if (command == BOOT)
        puts("Image transferred. Verify SPL and DDR on the serial console.");
    return 0;
}

static int execute(enum command command, const char *serial, const struct image *image,
                   unsigned mhz)
{
    /* Only set a flag in the handler. Unwind at a batch boundary, with
       the clock and mux cleanup still able to use USB. */
    struct sigaction action = {.sa_handler = stop, .sa_flags = SA_RESTART};
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGINT, &action, NULL) || sigaction(SIGTERM, &action, NULL) ||
        sigaction(SIGHUP, &action, NULL) || signal(SIGPIPE, SIG_IGN) == SIG_ERR) {
        perror("signal setup");
        return -1;
    }
    struct usb *u = usb_open(0x09fb, 0x6026, serial, 0);
    if (!u)
        return -1;
    struct mpsse engine = {.cancel = &interrupted};
    struct jtag j = {.engine = &engine};
    struct chain chain = {.tap = &j};
    int rc = mpsse_start(&engine, u);
    if (rc == 0) {
        rc = run(&chain, command, image, mhz);
        if (mpsse_stop(&engine) < 0)
            rc = -1;
    }
    if (usb_close(u) < 0)
        rc = -1;
    return rc;
}

int main(int argc, char **argv)
{
    static const struct option options[] = {
        {"serial", required_argument, NULL, 's'},
        {"mhz", required_argument, NULL, 'm'},
        {"help", no_argument, NULL, 'h'},
        {0}
    };
    enum command command;
    const char *serial = NULL;
    unsigned mhz = 15;
    if (argc < 2)
        goto invalid;
    if (!strcmp(argv[1], "scan"))
        command = SCAN;
    else if (!strcmp(argv[1], "status"))
        command = STATUS;
    else if (!strcmp(argv[1], "boot"))
        command = BOOT;
    else if (!strcmp(argv[1], "inspect"))
        command = INSPECT;
    else if (!strcmp(argv[1], "extract"))
        command = EXTRACT;
    else if (!strcmp(argv[1], "--help") || !strcmp(argv[1], "-h")) {
        usage(stdout);
        return 0;
    } else
        goto invalid;

    optind = 2;
    int ch;
    while ((ch = getopt_long(argc, argv, "s:m:h", options, NULL)) != -1) {
        switch (ch) {
        case 'h':
            usage(stdout);
            return 0;
        case 's':
            if (serial || !*optarg)
                goto invalid;
            serial = optarg;
            break;
        case 'm':
            if (command != BOOT || (strcmp(optarg, "1") && strcmp(optarg, "15")))
                goto invalid;
            mhz = (unsigned)atoi(optarg);
            break;
        default:
            goto invalid;
        }
    }
    bool offline = command == INSPECT || command == EXTRACT;
    int paths = command == EXTRACT ? 2 : command == INSPECT || command == BOOT ? 1 : 0;
    if (argc - optind != paths || (offline && serial))
        goto invalid;
    struct image image = {0};
    int rc = 0;
    if (paths) {
        rc = image_read(&image, argv[optind]);
        if (!rc) {
            printf("%s, %s, %zu JTAG bytes\n", image.format,
                   image.order == FPGA_FIRST ? "FPGA-first" : "HPS-first", image.size);
            fflush(stdout);
        }
    }
    if (rc == 0) {
        if (command == EXTRACT)
            rc = image_write(&image, argv[optind + 1]);
        else if (!offline)
            rc = execute(command, serial, &image, mhz);
    }
    free(image.data);
    return interrupted ? 128 + interrupted : rc < 0 ? 1 : 0;

invalid:
    usage(stderr);
    return 2;
}
