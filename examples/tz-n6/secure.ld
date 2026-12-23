/* STM32N657, démo TrustZone : image sécurisée en AXISRAM2, chargée par le débogueur.
 *   0x24100000-0x2417FFFF  image non sécurisée (octets de nonsecure.elf, section .ns_image)
 *   0x34180400-0x341FEFFF  monde sécurisé (alias sécurisé) : vecteurs, code, données, pile
 *   0x341FF000-0x341FF3FF  veneers des fonctions d'entrée (région NSC du SAU)
 * Le chargement se fait avant que le firmware ne configure RISAF3 et le SAU : tout est encore
 * sécurisé, la sonde écrit les deux moitiés. */
MEMORY
{
  NS_IMAGE (rx) : ORIGIN = 0x24100000, LENGTH = 448K
  S_RAM  (rwx)  : ORIGIN = 0x34180400, LENGTH = 507K
  NSC    (rx)   : ORIGIN = 0x341FF000, LENGTH = 1K
}
ENTRY(Reset_Handler)
_estack = ORIGIN(S_RAM) + LENGTH(S_RAM);
_sg_start = ORIGIN(NSC);                /* région NSC du SAU : toute la zone (ld place les */
_sg_end = ORIGIN(NSC) + LENGTH(NSC);    /* veneers après l'évaluation des symboles du script) */
SECTIONS
{
  .isr_vector : { KEEP(*(.isr_vector)) } > S_RAM
  .text : { *(.text*) *(.rodata*) . = ALIGN(4); } > S_RAM
  .data : { *(.data*) . = ALIGN(4); } > S_RAM
  .bss  : { _sbss = .; *(.bss*) *(COMMON) . = ALIGN(4); _ebss = .; } > S_RAM
  .gnu.sgstubs : ALIGN(32) { *(.gnu.sgstubs*) . = ALIGN(32); } > NSC
  .ns_image : { KEEP(*(.ns_image)) } > NS_IMAGE
}
