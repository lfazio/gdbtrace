# Firmware de test gdbtrace pour STM32VLDISCOVERY (STM32F100RB, Cortex-M3) : la démo FreeRTOS
# de ../freertos (main.c, noyau, port ARM_CM3), avec la configuration et le démarrage de cette
# carte. 8 Ko de RAM : piles aux cinq huitièmes, tas de 5,5 Ko, tampon RTT de 128 octets.
CC      = arm-none-eabi-gcc
K       = ../freertos/FreeRTOS-Kernel
P       = $(K)/portable/GCC/ARM_CM3
CFLAGS  = -mcpu=cortex-m3 -mthumb -g3 -Og -ffreestanding -Wall \
          -I. -I$(P) -I$(K)/include -DGDBTRACE_TASK_LOG_SIZE=32u \
          -DGDBTRACE_RTT_UP_SIZE=128u -DGDBTRACE_DEEP=2 '-DGDBTRACE_STACK(words)=((words)*5/8)'
# même choix de bibliothèque C que ../freertos (newlib-nano, sinon picolibc)
LIBC    = $(if $(filter /%,$(shell $(CC) -print-file-name=nano.specs)), \
            --specs=nano.specs --specs=nosys.specs, --specs=picolibc.specs)
LDFLAGS = -nostartfiles $(LIBC) -T link.ld -Wl,--gc-sections

SRCS = startup.c ../freertos/main.c ../common/gdbtrace_rtt.c ../common/gdbtrace_task_log.c \
       $(K)/tasks.c $(K)/queue.c $(K)/list.c $(K)/timers.c \
       $(P)/port.c $(K)/portable/MemMang/heap_4.c

vldiscovery-f100.elf: $(SRCS) FreeRTOSConfig.h link.ld Makefile
	$(CC) $(CFLAGS) $(LDFLAGS) $(SRCS) -o $@ -lc -lgcc

clean:
	rm -f vldiscovery-f100.elf
