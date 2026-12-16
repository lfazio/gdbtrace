# GdbTrace

Débogueur pour Cortex-M (et RISC-V sous QEMU) avec trace, construit sur **gdb** (GDB/MI) et des briques open source
(OpenOCD, QEMU, pyelftools, capstone). Interface **tkinter** habillée par ttkbootstrap (thèmes
clairs et sombres) ; pilotage en Python, par un
agent (serveur MCP) et par VS Code, nvim-dap ou Emacs (adaptateur DAP) ; rapports JUnit pour
l'intégration continue.

- **Débogage** : run-control, breakpoints à condition, compteur ou action, Go.Till et
  Step.Till, variables, mémoire, registres, périphériques (SVD), fautes décodées, RTOS
  (FreeRTOS, RIOT, ThreadX, Zephyr : tâches, piles et débordements, objets du noyau ; une tâche
  suspendue suivie comme la courante, registres FPU compris — pile, locales, expressions —,
  reprise d'une tâche, breakpoint limité à une tâche, temps des tâches), programmes de l'hôte
  et leurs threads.
- **Trace et mesures** : ITM/SWO, profil, trace de données du DWT, ETM (v3 et v4), MTB, timing
  par fonction et par chemin d'appel, distribution des durées, couverture de code, chrono et
  compteurs sans trace ; captures enregistrées sur disque et relues à mémoire bornée ; retour
  arrière dans la trace (registres et mémoire rejoués par Unicorn).
- **Cibles** : QEMU, OpenOCD, ST-LINK_gdbserver ou tout serveur gdb ; tables ROM CoreSight,
  MPU, caches (M7, M55), option bytes STM32, CMSIS-Packs, algorithmes de flash (FLM,
  `.stldr`), TrustZone, plusieurs cœurs et leur trace par un même funnel ; validé
  sur Nucleo-F746ZG, Nucleo-N657X0-Q (STM32N6), Nucleo-F446RE et Nucleo-F072RB. RISC-V 32 bits
  sous QEMU (`virt`) : CSR, fautes, FreeRTOS, trace simulée.

## Documentation

**[Wiki du projet](https://github.com/lfazio/gdbtrace/wiki)** : installation, démarrage rapide,
interface, breakpoints, données, RTOS, trace (SWO, ETM, MTB), cartes, scripting Python,
serveur MCP, référence des options, dépannage, jalons, architecture, tests.

Le wiki est aussi le sous-module `Documentations/` du dépôt : `git clone --recurse-submodules`,
ou `git submodule update --init` dans un dépôt déjà cloné ; `tools/publish_wiki.sh` y publie
les pages modifiées.

## Installation

```bash
sudo apt install python3-tk gdb-multiarch openocd qemu-system-arm gcc-arm-none-eabi
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'     # dev inclut capstone (trace ETM)
sudo apt install qemu-system-misc gcc-riscv64-unknown-elf picolibc-riscv64-unknown-elf   # RISC-V
sudo apt install device-tree-compiler cmake ninja-build      # démo Zephyr (tools/fetch_zephyr.sh)
```

## Démarrage rapide

```bash
make -C examples/firmware                                        # firmware de démo Cortex-M3
.venv/bin/python -m gdbtrace examples/firmware/demo.elf          # QEMU mps2-an385, sans matériel
.venv/bin/python -m gdbtrace examples/firmware/demo.elf --etm-sim   # + trace ETM simulée
make -C examples/riscv && .venv/bin/python -m gdbtrace examples/riscv/demo.elf --etm-sim   # RISC-V
make -C examples/threadx && .venv/bin/python -m gdbtrace examples/threadx/threadx.elf      # ThreadX
tools/fetch_riot.sh && make -C examples/riot && .venv/bin/python -m gdbtrace examples/riot/riot.elf --machine microbit
tools/fetch_zephyr.sh && make -C examples/zephyr && .venv/bin/python -m gdbtrace examples/zephyr/zephyr.elf
.venv/bin/python -m gdbtrace fw.elf --openocd configs/nucleo-f746zg.cfg   # sonde, OpenOCD
.venv/bin/python -m gdbtrace --config configs/nucleo-f446re.yaml # session décrite en YAML
.venv/bin/python -m gdbtrace fw.elf --batch --script s.py        # sans interface
.venv/bin/python -m gdbtrace.mcp --check                         # serveur MCP : bilan de l'environnement
```

Les autres commandes (STM32N6, Cortex-M0, ETM par SWO, MTB, programmes de l'hôte…) :
[Démarrage rapide](https://github.com/lfazio/gdbtrace/wiki/Démarrage-rapide).

## État

34 jalons, du run-control à la trace ETMv4, aux CMSIS-Packs, à TrustZone, aux puces à
plusieurs cœurs, au retour arrière, à l'intégration (DAP, JUnit), à RISC-V, aux caches, aux
option bytes, aux RTOS RIOT, ThreadX et Zephyr, au débogage dans une tâche suspendue (démos
RTOS sur Nucleo-F446RE et F072RB), à la trace par tâche (chaque instruction tracée rattachée
à sa tâche : listing, recherche, durées, arbre d'appels, couverture d'une tâche) et à une
interface modernisée (ttkbootstrap : thème clair ou sombre au menu Affichage, barre d'outils à
icônes, boîtes de dialogue et sélecteur de fichiers thémés, palette de commandes Ctrl+Maj+P,
raccourcis configurables, page d'accueil avec les configurations et ELF récents) et à une vue
Source d'IDE (coloration, recherche, aller à la définition et historique, valeur au survol,
menu contextuel avec Go jusqu'ici et Placer le PC, marge des exécutions tirées de la trace ou
du profil) ; le détail et ce qui reste à valider sur carte :
[Jalons](https://github.com/lfazio/gdbtrace/wiki/Jalons).

## Tests

```bash
xvfb-run -a .venv/bin/python -m pytest
```

Les tests lancent QEMU ; ceux qui demandent un outil absent, un écran ou une carte sont
ignorés. Tests sur carte et oracle OpenCSD : [Tests](https://github.com/lfazio/gdbtrace/wiki/Tests).
