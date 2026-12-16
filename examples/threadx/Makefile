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

SRCS = startup.c main.c ../common/gdbtrace_task_log.c $(wildcard $(T)/common/src/tx_*.c) $(wildcard $(P)/src/*.S)

# threadx-m4f.elf : la même démo sur un Cortex-M4F (QEMU mps2-an386). Le port cortex_m3/gnu
# sauve s16-s31 quand le compilateur a la FPU (__ARM_FP : même code que cortex_m4/gnu) ; plus
# le thread « fpu » (../common/gdbtrace_fpu.c : s16-s31 vivants d'un blocage à l'autre).
M4F_CFLAGS = $(subst -mcpu=cortex-m3,-mcpu=cortex-m4 -mfpu=fpv4-sp-d16 -mfloat-abi=hard,$(CFLAGS)) \
          -DGDBTRACE_FPU_TASK

# threadx-nucleo-f446.elf : Nucleo-F446RE (M4F à 16 MHz sur HSI, flash), démarrage de cette démo
# et carte mémoire de ../nucleo-f446 ; thread « fpu » aussi (configs/nucleo-f446re-threadx.yaml).
F446_CFLAGS = $(M4F_CFLAGS) -DCPU_HZ=16000000u

all: threadx.elf threadx-m4f.elf threadx-nucleo-f446.elf

threadx.elf: $(SRCS) ../firmware/link.ld
	$(CC) $(CFLAGS) $(LDFLAGS) $(SRCS) -o $@ -lc -lgcc

threadx-m4f.elf: $(SRCS) ../common/gdbtrace_fpu.c ../common/gdbtrace_fpu.h ../firmware/link.ld
	$(CC) $(M4F_CFLAGS) $(LDFLAGS) $(SRCS) ../common/gdbtrace_fpu.c -o $@ -lc -lgcc

threadx-nucleo-f446.elf: $(SRCS) ../common/gdbtrace_fpu.c ../common/gdbtrace_fpu.h ../nucleo-f446/link.ld
	$(CC) $(F446_CFLAGS) $(subst ../firmware/link.ld,../nucleo-f446/link.ld,$(LDFLAGS)) \
	    $(SRCS) ../common/gdbtrace_fpu.c -o $@ -lc -lgcc

clean:
	rm -f threadx.elf threadx-m4f.elf threadx-nucleo-f446.elf
