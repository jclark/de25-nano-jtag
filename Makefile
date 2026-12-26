CC ?= cc
CFLAGS ?= -O2 -g
CPPFLAGS += -I. -D_POSIX_C_SOURCE=200809L
WARN = -std=c11 -Wall -Wextra -Wpedantic -Wformat=2 -Wstrict-prototypes
BUILD ?= build
# Allow a locally unpacked Debian development package on runtime-only systems.
ifneq ($(wildcard work/libusb/usr/include/libusb-1.0/libusb.h),)
USB_CFLAGS = -Iwork/libusb/usr/include/libusb-1.0
USB_LIBS = -l:libusb-1.0.so.0
else
USB_CFLAGS = $(shell pkg-config --cflags libusb-1.0)
USB_LIBS = $(shell pkg-config --libs libusb-1.0)
endif

OBJDIR = $(BUILD)/obj
CORE = $(addprefix $(OBJDIR)/,main.o image.o ftdi.o mpsse.o jtag.o chain.o agilex.o hps_boot.o)
OBJECTS = $(CORE) $(OBJDIR)/usb.o $(OBJDIR)/fake_usb.o
PROGRAM = $(BUILD)/de25-nano-jtag
OFFLINE = $(BUILD)/offline

UV = uv run --directory python --locked

.PHONY: all check test typecheck lint format clean
all: $(PROGRAM)
$(PROGRAM): $(CORE) $(OBJDIR)/usb.o
	$(CC) $(LDFLAGS) -o $@ $^ $(USB_LIBS) $(LDLIBS)
$(OFFLINE): $(OBJECTS)
	$(CC) $(LDFLAGS) -Wl,--wrap=main,--wrap=getrandom -o $@ $^ $(LDLIBS)
$(OBJDIR)/usb.o $(OBJDIR)/fake_usb.o: CPPFLAGS += $(USB_CFLAGS)
$(OBJDIR)/%.o: %.c | $(OBJDIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) -MMD -MP -c $< -o $@
$(OBJDIR)/fake_usb.o: tests/fake_usb.c | $(OBJDIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) -MMD -MP -c $< -o $@
$(OBJDIR):
	mkdir -p $@
lint:
	$(UV) ruff check
format:
	$(UV) ruff format
typecheck:
	$(UV) ty check
test: $(PROGRAM) $(OFFLINE)
	DE25_OFFLINE=$(abspath $(OFFLINE)) $(UV) pytest
check: lint typecheck test
clean:
	$(RM) $(OBJECTS) $(OBJECTS:.o=.d) $(PROGRAM) $(OFFLINE)
-include $(OBJECTS:.o=.d)
