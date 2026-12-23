/* Octets de l'image non sécurisée (nonsecure.bin, depuis 0x24100000) dans tz-n6.elf : un seul
 * ELF à programmer. */
    .section .ns_image, "a"
    .incbin "nonsecure.bin"
