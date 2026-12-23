# Démo TrustZone pour Nucleo-N657X0-Q (STM32N657, Cortex-M55), en RAM (cavalier JP2 en 2-3).
#   tz-n6.elf      monde sécurisé (secure.c, -mcmse : RISAF3, SAU, fonctions d'entrée), plus les
#                  octets de l'image non sécurisée à 0x24100000 : le seul ELF à programmer
#   nonsecure.elf  monde non sécurisé (nonsecure.c), lié à la bibliothèque d'import secure_nsc.o :
#                  ses symboles par --add-symbols
# Deux images, comme un projet réel : dans une image unique, ld lie les appels non sécurisés à la
# fonction elle-même (__acle_se_…), pas à son veneer (SecureFault INVEP).
# Lancer : python -m gdbtrace examples/tz-n6/tz-n6.elf --stlink <numéro> --stlink-ap 1 \
#            --ram-boot --program --add-symbols examples/tz-n6/nonsecure.elf
#          (ou --config configs/nucleo-n657x0-q-tz.yaml)
CC      = arm-none-eabi-gcc
OBJCOPY = arm-none-eabi-objcopy
FLAGS   = -mcpu=cortex-m55+nofp+nomve -mthumb -mfloat-abi=soft -g3 -O0 -ffreestanding -Wall
LD      = $(FLAGS) -nostdlib -Wl,--no-warn-rwx-segments

all: tz-n6.elf nonsecure.elf

secure.o: secure.c Makefile
	$(CC) $(FLAGS) -mcmse -c $< -o $@

nonsecure.o: nonsecure.c Makefile
	$(CC) $(FLAGS) -c $< -o $@

# 1. image sécurisée seule : bibliothèque d'import (adresses des veneers, zone NSC fixe)
secure_nsc.o: secure.o secure.ld
	$(CC) $(LD) -T secure.ld secure.o -o secure-seule.elf -Wl,--cmse-implib,--out-implib=$@ -lgcc

# 2. image non sécurisée, liée aux veneers
nonsecure.elf: nonsecure.o nonsecure.ld secure_nsc.o
	$(CC) $(LD) -T nonsecure.ld nonsecure.o secure_nsc.o -o $@ -lgcc

nonsecure.bin: nonsecure.elf
	$(OBJCOPY) -O binary $< $@

ns_image.o: ns_image.S nonsecure.bin
	$(CC) $(FLAGS) -c $< -o $@

# 3. image complète ; --in-implib : les veneers gardent les adresses de l'étape 1
tz-n6.elf: secure.o ns_image.o secure.ld secure_nsc.o
	$(CC) $(LD) -T secure.ld secure.o ns_image.o -o $@ \
	    -Wl,--cmse-implib,--in-implib=secure_nsc.o,--out-implib=secure_nsc_final.o -lgcc
	cmp secure_nsc.o secure_nsc_final.o

clean:
	rm -f tz-n6.elf nonsecure.elf secure-seule.elf nonsecure.bin *.o
