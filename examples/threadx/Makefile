# Démo ThreadX de GdbTrace (QEMU mps2-an385, Cortex-M3). Noyau ThreadX v6.4.2 (Eclipse
# ThreadX, licence MIT : threadx/LICENSE.txt) : en-têtes, sources du noyau sans les vérifications
# d'arguments (txe_*, TX_DISABLE_ERROR_CHECKING), port cortex_m3/gnu.
CC      = arm-none-eabi-gcc
T       = threadx
P       = $(T)/ports/cortex_m3/gnu
CFLAGS  = -mcpu=cortex-m3 -mthumb -g3 -O0 -ffreestanding -Wall -Wno-unused-parameter \
          -I. -I$(T)/common/inc -I$(P)/inc \
          -DTX_DISABLE_ERROR_CHECKING -DTX_ENABLE_STACK_CHECKING \
          -DTX_ENABLE_EXECUTION_CHANGE_NOTIFY
LIBC    = $(if $(filter /%,$(shell $(CC) -print-file-name=nano.specs)), \
            --specs=nano.specs --specs=nosys.specs, --specs=picolibc.specs)
LDFLAGS = -nostartfiles $(LIBC) -T ../firmware/link.ld -Wl,--gc-sections

SRCS = startup.c main.c $(wildcard $(T)/common/src/tx_*.c) $(wildcard $(P)/src/*.S)

threadx.elf: $(SRCS) ../firmware/link.ld
	$(CC) $(CFLAGS) $(LDFLAGS) $(SRCS) -o $@ -lc -lgcc

clean:
	rm -f threadx.elf
