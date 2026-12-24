# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Projet

GdbTrace (paquet `gdbtrace`) : débogueur Cortex-M (et RISC-V sous QEMU) avec trace, construit sur gdb (GDB/MI), GUI tkinter. Tout
le projet est **en français** : docstrings, commentaires, libellés d'interface, messages
d'erreur, README, wiki et messages de commit. Les commentaires citent souvent le nom de commande
GdbTrace (Data.dump, Var.view, PER.view, Trace.List…) : garder ce vocabulaire. Le produit
s'appelle **GdbTrace** : ne citer aucun autre débogueur commercial dans le code ni la doc.

Le développement avance par jalons (page `Documentations/Jalons.md` du wiki). Messages de commit :
`Jalon N, étape M : résumé`, puis une liste à puces par module touché.

## Commandes

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'   # dev = pytest + capstone (ETM) + unicorn (retour arrière)
make -C examples/firmware        # demo.elf (Cortex-M3, QEMU mps2-an385)
make -C examples/freertos        # freertos.elf ; freertos-m4f.elf (M4F, QEMU mps2-an386, tâche fpu)
make -C examples/m0plus          # demo.elf Cortex-M0+ (QEMU -M microbit), tampon MTB réservé ; freertos.elf (port ARM_CM0)
make -C examples/nucleo-n6       # firmware de test STM32N6 (M55, en RAM, boucles v8.1-M, tampon ETR)
make -C examples/nucleo-g070     # firmware de test STM32G070RB (M0+, flash, sans ITM)
make -C examples/nucleo-f072     # firmware de test STM32F072RB (M0, 8 MHz ; démarrage et config de nucleo-g070)
make -C examples/nucleo-f446     # firmware de test STM32F446RE (M4F, flash, ETMv3 par SWO)
make -C examples/flashalgo       # algorithmes de flash de test (FLM, .stldr) et pack GdbTrace.QEMU_DFP
make -C examples/tz-an505        # TrustZone (QEMU mps2-an505) : secure.elf + nonsecure.elf (--qemu-load), rappel NS → S → NS
make -C examples/tz-n6           # TrustZone sur la N6 : tz-n6.elf (sécurisé, porte nonsecure.elf), deux éditions de liens
make -C examples/multicore-an521 # deux Cortex-M33 (QEMU mps2-an521, --core cpu1=2)
tools/fetch_pico_sdk.sh          # Pico SDK et picotool dans .cache (chaîne Debian : picolibc, libstdc++-arm-none-eabi)
make -C examples/rp2350          # RP2350 (deux M33, RP2350-Zero) : FreeRTOS sur le cœur 0, boucle sur le cœur 1, tampon de trace ; CLK_KHZ=… ; + faults-rp2350.elf, terminal-rp2350.elf
make -C examples/rp2350 probe    # rp2350-30mhz.elf (build-30mhz) : port de trace capturé par la sonde (configs/rp2350-zero-probe.yaml)
make -C examples/riscv           # RISC-V rv32imac (QEMU virt) : demo.elf (fautes, CLINT), freertos.elf
make -C examples/faults cartes   # démo des fautes pour F746, F446, F072 (flash) et N6 (RAM) ; examples/terminal cartes : F746, F446, F072
tools/fetch_riot.sh              # sources de RIOT 2026.10 dans .cache/riot (sinon test_riot ignoré)
make -C examples/riot            # démo RIOT : riot.elf (micro:bit, QEMU -M microbit ; BOARD=… pour une carte)
make -C examples/riot BOARD=nucleo-f446re   # riot-nucleo-f446re.elf (thread fpu) ; BOARD=nucleo-f072rb : riot-nucleo-f072rb.elf
make -C examples/threadx         # démo ThreadX : threadx.elf (QEMU mps2-an385), threadx-m4f.elf (an386), threadx-nucleo-f446.elf ; noyau v6.4.2 dans le dépôt
tools/fetch_zephyr.sh            # Zephyr v4.5.0 + CMSIS dans .cache/zephyr (dtc, cmake, ninja, west) ; --stm32 : + hal_stm32
make -C examples/zephyr          # démo Zephyr : zephyr.elf (mps2/an385, arm-none-eabi-gcc : gnuarmemb), zephyr-m4f.elf (mps2/an386, fpu.conf)
make -C examples/zephyr nucleo   # zephyr-nucleo-f446re.elf (nucleo.conf : FPU partagée, CONFIG_DEBUG_THREAD_INFO ; hal_stm32)
.venv/bin/python -m gdbtrace examples/firmware/demo.elf               # GUI sur QEMU
.venv/bin/python -m gdbtrace examples/firmware/demo.elf --etm-sim     # + trace ETM simulée
.venv/bin/python -m gdbtrace fw.elf --batch --script s.py             # sans GUI
.venv/bin/python -m gdbtrace --config configs/qemu-freertos.yaml      # session décrite en YAML
.venv/bin/python -m gdbtrace.mcp                                       # serveur MCP (stdio)
.venv/bin/python -m gdbtrace.mcp --check                               # bilan de l'environnement
.venv/bin/python -m gdbtrace.dap                                       # adaptateur DAP (stdio) : VS Code, nvim-dap
.venv/bin/python -m gdbtrace fw.elf --batch --script t.py --junit r.xml  # cas test_* → rapport JUnit
.venv/bin/python -m gdbtrace fw.elf --swo-config --trace-record c.bin  # capture sur disque ; relue par --trace-file c.bin

xvfb-run -a .venv/bin/python -m pytest                 # suite complète
.venv/bin/python -m pytest tests/test_etm.py -k rtos   # sous-ensemble
.venv/bin/python -m pytest tests/test_etm.py::test_roundtrip_matches_qemu
tools/build_opencsd.sh           # oracle OpenCSD dans .cache/ (active test_opencsd_*)
tools/release_check.sh           # release : toute la suite, cartes de test exigées
git submodule update --init      # Documentations/ : le wiki GitHub (sous-module)
tools/publish_wiki.sh "message"  # pages modifiées : commit et push du wiki, pointeur indexé
tools/publish_wiki.sh --pull     # pages modifiées sur GitHub : sous-module mis à jour
```

Outils externes : `qemu-system-arm`, `gdb-multiarch`, `arm-none-eabi-gcc`, `xvfb-run` ; RISC-V :
`qemu-system-riscv32` (apt `qemu-system-misc`), `riscv64-unknown-elf-gcc` et picolibc. Les
tests qui en ont besoin sont **ignorés** (skip) s'ils manquent, comme les tests GUI sans
`DISPLAY` et le test OpenCSD sans `.cache/opencsd` : un « passed » peut donc masquer des
tests non exécutés, vérifier les skips. Les fixtures `elf` / `rtos_elf` de
`tests/conftest.py` recompilent les firmwares (`make`) ; `session` / `rtos_session` lancent
QEMU sur un port libre. `pythonpath` inclut `tests/`, d'où `from conftest import …`.
Aucun linter n'est configuré.

Documentation : `Documentations/` est le wiki GitHub lui-même, en **sous-module** (URL
relative `../gdbtrace.wiki.git`, branche `master`) : Home, _Sidebar, une page par thème
(Lancer-GdbTrace, Trace-ETM, Scripting, Serveur-MCP, Référence-des-options…), liens entre
pages en `[texte](Nom-de-page)`. Le README reste court et renvoie au wiki. Une page modifiée
se publie en deux commits : dans le sous-module (poussé vers le wiki **avant** le dépôt,
`tools/publish_wiki.sh "message"`, ou `git push --recurse-submodules=on-demand`), puis le
pointeur du sous-module dans le commit du dépôt. Pages éditées sur GitHub :
`tools/publish_wiki.sh --pull`. Sans le sous-module, `tests/test_docs.py` est ignoré. Le wiki
ne s'atteint pas depuis une session cloud : elle ne peut ni lire ni modifier la doc, et dit
dans son compte rendu les pages à mettre à jour depuis le poste de l'utilisateur.
`git pull --rebase origin main` avant chaque commit : les commits qui arrivent sur le distant
viennent des tests sur carte.

Tests sur carte (`tests/test_board_f746.py`, Nucleo-F746ZG, firmware `examples/nucleo-f746`
flashé ; `tests/test_board_n6.py`, Nucleo-N657X0-Q, `examples/nucleo-n6` chargé en RAM par
ST-LINK_gdbserver ; `tests/test_board_m0.py`, Nucleo-G070RB et Nucleo-F072RB, fixture
paramétrée par carte (`-k g070`, `-k f072`), `examples/nucleo-g070` / `nucleo-f072` flashés,
sans trace, run-control et chrono éprouvés dans `extra`, temps des tâches par le journal en
RAM ; `tests/test_board_f446.py`, Nucleo-F446RE,
`examples/nucleo-f446` flashé, ETMv3 par SWO en start/stop sur `worker_step`, plus un filtre
par plage en batch comparé à OpenCSD ; `tests/test_board_rtos.py`, démos RIOT (F446, F072),
ThreadX et Zephyr (F446) par `configs/<carte>-<rtos>.yaml` avec `rtos: auto`, paramétré par
démo (`-k riot-f446`…) : vues RTOS et Temps des tâches (journal en RAM), suivi, `go_task`,
breakpoint par tâche, contexte FPU, threads d'OpenOCD comparés aux nôtres (`OPENOCD_EXACT` : ce
qu'OpenOCD 0.12 lit juste), firmware de test habituel reflashé à la fin, `boards.reflash` ;
`tests/test_board_faults.py`, vraies fautes et semihosting d'OpenOCD (`-k f746`, `f446`, `f072`, `n6`,
`rp2350`), démos `make cartes` (RP2350 : par le Pico SDK, `examples/rp2350`, gestionnaires `isr_*`
du SDK ; faute 8 = BusFault précise sur le M33), par OpenOCD dans les deux modes de la ST-LINK
(CMSIS-DAP : un seul, vector catch), firmware habituel remis ;
`tests/test_board_trustzone.py`, N6, démo `examples/tz-n6` par `configs/nucleo-n657x0-q-tz.yaml` :
pile des deux mondes, SAU, registres bancaires, SecureFault, pas à pas sur CLRM/BLXNS, Step / Step.Over
/ Finish aux changements de monde, vues, puis
session habituelle ; `tests/test_board_rp2350.py`, RP2350-Zero derrière une sonde debugprobe
(CMSIS-DAP 2e8a:000c, `BoardSpec.probe`, CHIP_ID lu par l'OpenOCD de Raspberry Pi, `openocd_bin`),
en `--batch` par `configs/rp2350-zero.yaml` : CTI à chaque breakpoint, trace des deux cœurs par
la FIFO (cœur 0 = OpenCSD), reset, ITM d'un cœur (Var.TRACE de `produced` : arrêts par tâche, l'anneau
ne garde que la fin) ; `-k gui` : session GUI (`rp2350_passes` : sécurité, SAU, suivi, trace du cœur 0) ;
`-k probe` : port de trace parallèle capturé par la
sonde, firmware `feature/tpiu-capture` du fork, `configs/rp2350-zero-probe.yaml`, `GDBTRACE_PROBE_WIDTH`,
firmware à 150 MHz remis).
Chaque test sur carte lance la session de sa
configuration (`--config configs/<carte>.yaml`) ; `tests/test_config.py` vérifie qu'elle
redonne exactement les arguments de la session de test. Options : `--boards=auto|require|skip` (`tests/boards.py` trouve la sonde par
`/sys` puis l'IDCODE, lu par OpenOCD ou ST-LINK_gdbserver). Le GUI tourne par le vrai
`main()`, `App.mainloop` remplacé par le scénario commun `boards.run_gui` ; le contenu de
chaque vue est relevé (`boards.dump_views`, dans `tests/artifacts/board-<carte>.json`) puis
vérifié vue par vue, avec la latence de la boucle Tk. Les tests laissent la carte sans ETM,
mais avec son firmware de test.

## Architecture

### Couches

`GdbMI` (`core/gdb_backend.py`) → `Session` (`core/session.py`) → consommateurs :
`App` (GUI), `ScriptAPI` (objet `gdbtrace` de la console et des scripts), mode `--batch`
(`__main__.py`), serveur MCP (`mcp.py`), adaptateur DAP (`dap.py`).

- Adaptateur DAP (`dap.py`, `python -m gdbtrace.dap`, extension `vscode/gdbtrace`) : sur une
  `BatchSession` comme le MCP (mêmes descripteurs dupliqués) ; messages `Content-Length`.
  `launch` (program, config, args) connecte puis envoie `initialized` (`_after` : événement
  après la réponse) ; les arrêts de la connexion ne sont pas rapportés (`_launching`). Les
  événements de la session sont traduits dans le thread lecteur sans appeler gdb (`_on_event`,
  `_stop_body`) ; un arrêt ou une reprise périme frames, références de variables et objets
  variables de gdb (`_invalidate`, supprimés au `stackTrace` suivant). Les pas (`_resume`)
  tournent dans un fil : `Session.step*` est synchrone. Breakpoint posé cible en marche :
  `_while_stopped` (arrêt et reprise silencieux, `_silent` ; l'arrêt d'un breakpoint à message
  est le nôtre, un autre arrêt est rapporté). Threads : ceux de gdb, `CORE_BASE + k` (autres
  cœurs), `TASK_BASE + k` (tâches FreeRTOS, pile par `freertos.task_context`, pas refusés).
  `stepBack` / `reverseContinue` reculent dans la trace (`gdbtrace.replay` : ligne ou
  instruction, breakpoint précédent ; `ScriptAPI.step_back` / `reverse_continue` gardent ces
  noms) ; tant qu'une position de retour est en cours (`_replaying`), `next` / `stepIn` /
  `stepOut` / `continue` avancent dans la trace jusqu'à l'état réel, et la pile et les
  registres sont ceux du rejeu (clé de cadre `("retour", 0)`). Sans trace : refus dit.
- `BatchSession` (`__main__.py`) : session sans GUI (connexion, programmation, trace,
  `ScriptAPI`), commune à `--batch` et au serveur MCP ; `check_args` contrôle les options
  pour les deux. Serveur MCP : JSON-RPC sur stdio, une ligne par message, une session à la
  fois ouverte par l'outil `connect` (options de la ligne de commande). Les descripteurs 0 et
  1 sont dupliqués pour le protocole puis remplacés (/dev/null, stderr) : un fils (gdb, QEMU)
  ne doit ni lire les requêtes ni écrire dans les réponses. Chaque outil capture stdout/stderr
  dans son résultat ; les événements du thread lecteur (actions, sortie du programme) sont
  gardés pour le résultat suivant. Un outil sur une méthode de `ScriptAPI` est déclaré dans
  `TOOLS` (`_tool` : titre, annotations `read_only` / `destructive`) et implémenté par
  `tool_<nom>`, mêmes paramètres que le schéma (vérifié par `tests/test_mcp.py`). Le
  `.mcp.json` du dépôt le lance par `sh -c` (pas de `${…}` : Claude Code ne les développe pas
  toujours) : projet = `$CLAUDE_PROJECT_DIR` sinon `$PWD`, interpréteur = `$GDBTRACE_PYTHON`,
  sinon le venv du dépôt, sinon `python3` ; `--root` : le répertoire du projet devient le
  répertoire courant (chemins des outils relatifs à lui) ;
  `--check` / outil `check` : bilan de l'environnement (`environment_report`).

- `GdbMI` : un thread lecteur ; chaque commande porte un jeton et attend sa réponse dans une
  queue. Les abonnés sont appelés **dans le thread lecteur** et ne doivent jamais bloquer.
  `console()` capture la sortie CLI sans la diffuser (commandes internes `ptype`,
  `info line`…) et sérialise les appels.
- `Session` : utilisable depuis n'importe quel thread ; état `disconnected | stopped |
  running` ; événements via `on_event(kind, data)` ; `add_resume_hook()` est appelé avant
  **toute** reprise (go, step, next, finish, until), quel que soit l'appelant.
  Arrêts internes (MTB en AUTOHALT) : `set_stop_interceptor(fn)` peut déclarer interne un arrêt
  `signal-received` **non demandé pendant un Go** (jamais après `halt()`, ni pendant un pas)
  — aucun événement, état « running » ; le propriétaire vide la MTB puis appelle
  `resume_internal()` (relance silencieuse) ou `deliver_stop()`. L'intercepteur tourne dans le
  thread lecteur : il ne fait que lancer un fil de travail.
  Breakpoints à action (`BreakAction`, `break_options`) : un arrêt sur un breakpoint ou
  watchpoint à action pendant un Go est interne aussi. L'action tourne dans un fil
  `gdbtrace-action`, puis `resume_internal()` ou `deliver_stop()`.
  - Tant que des actions existent, la sortie console de gdb est retenue pendant la marche :
    la bannière d'un arrêt d'action est jetée, le reste est livré à l'arrêt visible.
  - Watchpoint de Go.Till : transitoire (`_transient`), masqué de `breakpoints()` et
    supprimé à la reprise suivante.
  - `step_till` / `step_change` (`_step_loop`) font une seule reprise : arrêts intermédiaires
    silencieux (`_looping`, `state` reste « running »), un `running` et un `stopped`.
- `TargetServer` (`core/target.py`) : `QemuTarget` (défaut, charge l'ELF lui-même,
  `needs_load=False`), `OpenOcdTarget`, `StLinkTarget`, `RemoteTarget` (+ `--tcl` optionnel), et
  `NativeTarget` (`target.native`) : programme de l'hôte exécuté par gdb lui-même
  (`-exec-run --start`, arrêt à `main`), dans son propre pseudo-terminal (sinon il partage
  les tubes MI de gdb), état `exited` à sa fin, `restart()` ; sa sortie est lue et livrée sous
  `_tty_lock`, et `_settle_tty` attend 30 ms sans rien en attente avant « exited » (octets
  encore dans le tampon du tty). `live_memory()` fournit le canal
  mémoire latéral (natif : `/proc/<pid>/mem`), ou `None`. `attach_pid` (`--pid`) :
  `-target-attach`, pas de relance, détaché à la déconnexion. `NativeRemoteTarget` (programme
  natif derrière gdbserver) : ne jamais sonder le port (gdbserver garde la sonde comme client) ;
  préchargé (`gdbserver :port prog`) → jusqu'à `main`, sinon `--multi` → `set remote exec-file`.
  Un OpenOCD qui ne démarre pas est expliqué d'après son journal (`explain_openocd_failure` :
  mauvaise sonde — IDCODE inattendu —, sonde déjà prise, numéro de série inconnu), avec
  les sondes ST-LINK branchées (`stlink_probes`, lues dans /sys).
- Non-stop (`non_stop`, natif) : `-gdb-set non-stop on` avant tout lancement ; un *running /
  *stopped par thread (`Session._on_mi_nonstop`, `thread_states`). L'état de la session est
  celui du thread **suivi** (`focus`) ; gdb ne change pas de thread courant quand un autre
  s'arrête, et `--thread` le change : `select_focus()` avant tout rafraîchissement des vues
  (`ViewManager.refresh_all`) et dans `wait_stopped`. Go / Break : `--all`.
- `StLinkTarget` : ST-LINK_gdbserver (lancé `-e -g`, prêt quand il écrit « Waiting for
  debugger connection » : ne jamais sonder son port, une connexion arrête le cœur) derrière
  `RspRelay` (`core/rsp_relay.py`), auquel gdb se connecte. Le relais glisse ses propres
  paquets `m`/`M` (`RelayMemory`, le canal en direct) quand gdb n'attend rien ou que la cible
  tourne, retient gdb pendant ce temps, retire les paquets « O » hors d'une marche, et fait le
  reset système (AIRCR, détachement, reconnexion, poignée de main de gdb rejouée : après
  SYSRESETREQ le serveur refuse toute reprise). Pas à pas matériel annoncé (`hardware_step` :
  `vContSupported+`, actions `C`/`S`, ramenées à `c`/`s` par `plain_resume`) : sans lui, gdb pas
  à pas en logiciel d'après son décodeur, qui lit CLRM (v8.1-M) comme un LDM chargeant le pc (le
  cœur part) ; le `OK` que le serveur répond à un `vCont` avant le paquet d'arrêt est retiré
  (`_resume_ok`, all-stop), sinon une requête du relais en marche le prend pour sa réponse. `ram_boot` (STM32N6) : reset, puis `load` et
  VTOR/sp/pc pris dans la table des vecteurs (`after_load`, aussi après le `load` de la
  connexion). `verify_by_read` : le CRC de `compare-sections` est faux sur un N6.
- Configurations (`core/config.py`, `SessionConfig`) : le YAML (sections `cible`, `serveur`,
  `os`, `script`, `couverture`, `trace` ; clés = noms des options sans tirets) **se traduit en
  arguments** de `build_parser()` (`to_argv`), puis passe par `validate(args)` (règles entre
  options, communes à la ligne de commande et aux configurations), `build_target`,
  `setup_trace`. `parse_command_line` fusionne `--config` et la ligne de commande (valeur
  remplacée, liste complétée, serveur d'un autre type remplacé avec `SERVER_OPTION_DESTS`).
  Chemins relatifs au YAML, sauf `.cfg` OpenOCD et SVD par son nom (`svd.locate` /
  `find_svd`, STM32CubeIDE) s'ils n'y sont pas. Le GUI : `start_gui_session(app, args)` est le
  seul chemin de lancement (`main()` et Configuration › Connecter) ; ouvrir une configuration
  (`App.apply_config`) ne connecte pas ; `App.apply_os_views` (FreeRTOS : rtos, tasktime ;
  Pthread : threads) et `os_hidden` retiré de `known_kinds` du layout ; un Connecter en
  attente est annulé par Fermer (`_start_token`). Pendant `App.connect`, les arrêts de la
  connexion (arrivée, programmation) ne rafraîchissent pas les vues (`_connecting`) : elles
  n'ont pas encore le programme (vue Mémoire en 0x20000000, illisible sur une N6) ; `done`
  rafraîchit tout, `_end_connect` aussi en cas d'échec. Boîte de dialogue : `gui/config_dialog.py`
  (`ConfigEditor`, non bloquante, `on_ok`).
- Fautes (`core/fault.py`) : cadre empilé et EXC_RETURN pris au pseudo-cadre « <signal handler
  called> » de gdb (`$sp` = base, `$pc` = EXC_RETURN, MI `--thread --frame`) ; ARMv6-M et
  ARMv8-M Baseline (CPUID) : jamais lire CFSR/HFSR (zone réservée), cause déduite de
  l'instruction. `FaultCatch` : vector catch (DEMCR, `cortex_m vector_catch` d'OpenOCD), sinon
  breakpoints sur les gestionnaires de la table des vecteurs (QEMU : DEMCR lu à 0 ; OpenOCD par
  `hla_swd`, reconnu à l'absence de la commande : il réécrit DEMCR à chaque reprise, une relecture
  à l'arrêt ne le montre pas ; `STLINK_DAP=1` → `dapdirect_swd` dans `configs/nucleo-*.cfg`).
  Base du cadre : PSP si EXC_RETURN bit 2, le `$sp` du pseudo-cadre est celui du gestionnaire
  (MSP), faux pour une tâche. Vue Faute,
  `App.report_fault` à chaque arrêt (une lecture d'ICSR hors faute).
- TrustZone (`core/security.py`, jalon 23) : monde du cœur par `sp` comparé à `msp_s`/`psp_s`/
  `msp_ns`/`psp_ns`, DSCSR.CDS pour départager (QEMU : 0) ; `App.security` à chaque arrêt
  (barre d'état, vues Registres, Pile, Système). gdb s'arrête au changement de monde
  (« previous frame inner » après un SG, pseudo-cadre FNC_RETURN) : `world_backtrace`
  écrit les registres du cadre (`_context`, remis ensuite) et redemande la pile ; appelant
  sécurisé pris dans le cadre FNC_RETURN ; depuis le non sécurisé sous QEMU, mémoire
  sécurisée par `QemuQmp.read_physical` (xp). Appel BLXNS en ligne de GCC sur l'ARMv8.1-M
  (`stmdb`, `sub`, `vlstm`, `clrm`, `blxns`, sans CFI) : r4-r11 de l'appelant repris dans la pile
  sécurisée (`_inline_nscall`). Gestionnaire sécurisé qui a interrompu le NS : cadre FNC_RETURN au
  MSP_S de l'entrée (sp du pseudo-cadre, `handler_sp`). Adresse de retour acceptée seulement dans
  le code des ELF (`in_code`) et après un BLXNS : une lecture à une adresse sans mémoire a bloqué
  l'AP du cœur d'une N6 jusqu'à une coupure. Registres du SCS : la sonde y accède dans l'état du
  cœur ; `banked_scs` choisit le banc par DSCSR.SBRSEL (relu, remis), sinon l'alias 0xE002xxxx
  depuis le sécurisé (QEMU ; lu à 0 par la sonde de la N6) : MPU et CFSR non sécurisés, SAU
  depuis le non sécurisé (`session_sau`). `fault` : cadre sur la pile du monde interrompu
  (EXC_RETURN.S). Pas aux changements de monde (`world_step`, appelé par `Session.step` /
  `step_over` / `step_out` après `_task_step`) : gdb enjambe une fonction d'entrée (Step), s'arrête
  dans l'appelée non sécurisée (Step.Over d'un BLXNS) et ne revient pas d'elle (Finish : QEMU
  refuse, la sonde de la N6 repart sans fin). Step depuis le NS : `bl` de la ligne suivis dans le
  code des ELF (`code_bytes`, `entry_behind` : stubs `ldr.w pc, [pc]` / `b.w`, puis SG + B.W),
  breakpoints masqués après le prologue (`after_prologue` : fin de la première ligne), et sur
  chaque `blx rN` de la ligne (`register_calls` : le registre y dit la fonction appelée) ; retour
  vers le sécurisé : adresse et sp pris au cadre FNC_RETURN (`nonsecure_return`,
  `WorldFrame.fnc_return`), breakpoint conditionné par `$sp`. Une reprise vue de l'extérieur
  (`Session.chain` : commande, puis à chaque arrêt `after(arrêt, sur_un_des_nôtres)` décide de
  la suite) ; seulement si le code change de monde (`crosses_worlds` : `.gnu.sgstubs` ou BLXNS,
  une fois par ELF) ; FNC_RETURN illisible : Finish refusé (jamais celui de gdb).
  `Session.secure_reader` (posé par `ScriptAPI`) : la lecture de la mémoire sécurisée de QEMU.
- Plusieurs cœurs (`core/cores.py`) : `--core NOM[=N|=HÔTE:PORT][,ELF]` ; processus N du
  même serveur = inférieur du même gdb (`Session.add_process`, `schedule-multiple`,
  `scheduler-locking step`) ; autre serveur = sa `Session` (pas de non-stop chez QEMU ni
  OpenOCD). `App.select_core` remplace `app.session` (et `api.s`) par celle du cœur ;
  `App._session_event` ne livre aux vues que les événements de la session affichée.
  Trace de plusieurs cœurs (jalon 28) : un ID de trace par cœur derrière le même funnel (2 :
  la session ; 3, 4… dans l'ordre de `--core`), `add_core_traces` (`__main__.py`, batch et
  `App.set_cores`) → `TraceManager.add_core_trace` (une `EtmTrace` par cœur, `core_traces`,
  `core_ids`) ; `TraceSession.add_etm_stream` route chaque ID vers le décodeur de son cœur
  (son fil, `_CoreStream`, validé à l'arrêt) ; ETM d'un autre cœur par sa session, sans le
  TPIU (`EtmConfig.tpiu=False`, `configure_core_etm`). Les vues et l'API montrent
  `TraceManager.shown_etm` (`show_core`, posé par `App.select_core` et `ScriptAPI.core`).
  Sous QEMU (`-accel tcg,…,thread=single` : journal non entremêlé), `qemu_log.parse(cpu=N)` par
  CPU, chaque chemin encodé puis entrelacé en trames TPIU (`tpiu.frame_streams`) et séparé
  par le même déformateur (`QemuEtmSim._convert_cores`) ; OpenCSD à deux sources sur un
  tampon redonne les deux chemins (`tests/test_funnel.py`). ITM, MTB, retour arrière et trace
  sur disque : cœur de la session seulement.
  CTI (`core/cti.py`, `cti_sync`, validé sur la RP2350) : **un canal par cœur** (k émet sur k,
  reçoit les autres : INEN0 = 1<<k, OUTEN0 = groupe sans k, GATE = groupe ; un canal partagé se
  redemandait l'arrêt). La sortie (EDBGRQ) est **verrouillée** jusqu'à CTIINTACK, et un cœur
  dont la demande est posée ne fait même pas un pas : `go_all` = `step_off_breakpoints`
  (cœur sur un breakpoint : son CTI acquitté, `monitor step`, `flushregs` ; sinon l'impulsion
  du pas de gdb arrête les autres), puis `acknowledge_all`, puis les reprises ; le resume hook
  saute une fois après. Aucun serveur ne doit acquitter à la reprise (`resume-start` d'OpenOCD
  effaçait l'arrêt demandé par un cœur reparti juste avant). Arrêt non demandé (Go d'un cœur,
  breakpoint à condition) : l'intercepteur juge — dû au CTI et aucun autre cœur arrêté en
  `SETTLE` (0,3 s) → acquitté, `resume_internal`, sinon `deliver_stop`. Break de tous
  (`halt_all`) : le premier cœur seulement, les autres attendus (`HALT_WAIT`) — interrompre un
  cœur que son CTI vient d'arrêter, OpenOCD l'applique à la reprise suivante (deux arrêts jugés
  internes, chaque session attendant l'autre). Survit au reset système ; désarmé à la déconnexion
  (`add_disconnect_hook`) et d'abord pour tous les cœurs ensemble (`cti.release`, par
  `CoreSet.close` : la déconnexion d'un cœur l'arrête, son CTI arrêtait l'autre ; un cœur qui
  part, `Session._leaving`, n'est pas un arrêt), ceux d'une session précédente à la connexion
  (`disarm_stale`).
  Cœur relancé derrière sa session (RP2350 : `multicore_launch_core1` remet le cœur 1 à zéro par
  le PSM, demande d'arrêt du débogueur comprise ; OpenOCD ne le dit pas à son gdb) : `CoreSet.resync`,
  resume hook (en tête) et arrêt visible de la session principale, lit DHCSR des sessions « stopped »
  (C_DEBUGEN et pas S_HALT : en marche ; QEMU lit 0), relance la session (OpenOCD accepte la reprise
  d'un cœur en marche) et le dit.
- Retour arrière (`trace/replay.py`, jalon 25) : `ReplayManager` prend un instantané
  (registres, sections inscriptibles de l'ELF, pile jusqu'au sommet de la table des vecteurs)
  à chaque reprise une fois activé (`--replay`, `gdbtrace.replay.enable()`), après la fin du
  décodage de l'exécution précédente, ancré sur `EtmTrace.appended` (= `events_total`) ;
  `resets` d'`EtmTrace` rend les instantanés d'avant une remise à zéro caducs. Position = index
  de Trace.List (0 : l'état réel). `Replayer` : Unicorn (Thumb, classe M) exécute chaque Step ;
  entrées / retours d'exception faits à la main (pas de NVIC : `bx lr` vers EXC_RETURN lève
  UC_ERR_EXCEPTION avec pc = EXC_RETURN) ; une instruction IT emporte tout son bloc (Step du
  bloc sautées, registres du bloc inconnus au milieu) ; une exception prise dans le bloc le
  range (`_it_stack`, par niveau) : ses Step restantes sont sautées après le retour, jamais
  rejouées (soft-float `__addsf3`) ; un pc de retour connu qui ne suit pas la trace compte comme
  désynchronisation ; noms de capstone `ip`/`fp`/`sb`/`sl`
  ramenés à r12/r11/r9/r10 ; inconnu propagé depuis les lectures de périphérique ou hors
  instantané ; une désynchronisation (Unicorn ailleurs que la trace sans inconnu en cause)
  rend les registres inconnus. Pas par ligne (`line_move`, avant et arrière) : seules les
  positions de profondeur d'exception ≤ celle du départ comptent (`exception_depths`) — un
  gestionnaire pris pendant la ligne est enjambé, depuis un gestionnaire on sort vers le code
  interrompu ; une entrée enchaînée (`ExcEntry.tailchain`) remplace l'exception du sommet de
  la pile (`walk_stack`). Vue `replay` (Retour arrière), « Retour ici » de la vue Trace,
  outils MCP `replay_*`. Validé contre QEMU pas à pas (`tests/test_replay.py`).
- RISC-V (`core/arch.py`, jalon 27, QEMU seulement) : architecture lue dans l'ELF
  (`Session.arch` / `riscv`, `App.riscv`, `TraceManager.arch`) ; un ELF RISC-V n'est pas un
  programme natif ; `QemuTarget` : `qemu-system-riscv32 -M virt -bios none` (ROM de reset à
  0x1000, ELF à 0x80000000) ; reset : pc à l'entrée de l'ELF. Rien du Cortex-M n'est lu (CPUID,
  tables ROM, ICSR, TrustZone, MPU) ; `validate()` refuse les options du Cortex-M
  (`CORTEX_M_ONLY`), `ScriptAPI._need_cortex_m` les fonctions (MPU, SAU, CoreSight, compteurs).
  Registres : noms de l'ABI, groupe CSR décodé. Fautes (`core/fault_riscv.py`, aiguillé par
  `core/fault.py`) : mcause (exception hors ebreak/ecall) dans le gestionnaire de `mtvec`,
  mepc → ligne (`info line`, le mode source de `-data-disassemble` ne donne que les lignes qui
  commencent dans l'intervalle), mtval ; arrêt sur faute = breakpoint conditionné par
  `$mcause` sur le gestionnaire (évalué à chaque trap). Chrono : `mtime` du CLINT (10 MHz,
  `Chrono.timebase`). Trace simulée (`trace/riscv_trace.py`) : journal de QEMU →
  `Step`/`ExcEntry`/`ExcReturn` versés par `feed_events` (pas d'encodeur), `RiscvImage`
  (capstone RV32C, immédiats relatifs), traps numérotés `RISCV_EXC_BASE + mcause`
  (`itm.exception_name`), modèle de cycles simple ; le code hors de l'ELF (ROM de reset) est
  tracé, sans instruction connue. FreeRTOS : port « RISCV » (cadre de portContext.h, 31 mots),
  ra initial à 0 (frame factice retirée par `drop_exit_frames`), journal des tâches horodaté
  par mtime (`TraceManager.task_clock_hz`) ; `examples/freertos/main.c` partagé (`__riscv`).
- RTOS (`core/rtos/`, jalon 29) : registre `core/rtos/__init__.py` (`KINDS`, `LABELS`, `detect`,
  `layout_for`) et aiguillage d'après `layout.kind` ; chaque module (`freertos`, …) suit le
  contrat décrit en tête (`layout_from_session`, `snapshot`, `task_context`, `namer`,
  `current_task_reader`, `current_expr`…) ; modèle commun `core/rtos/model.py` (`Task`,
  `KernelObject`, `RtosSnapshot`). Les consommateurs (API, MCP, DAP, vues RTOS / Profil /
  Temps des tâches, `--os`, `OS_VIEWS`, boîte de dialogue) ne passent que par le registre.
  Breakpoint par tâche : `break_(…, task=)` (MCP `break`, menu de la vue RTOS) ajoute la
  condition `current_expr == bloc de contrôle` ; dans une interruption, la tâche courante est
  l'interrompue. Débordement de pile (`model.stack_overflow`, `RtosSnapshot.overflows`) : moins
  de 16 octets au motif de remplissage au fond, ou SP hors de la pile (pas celui, périmé, de la
  tâche courante en marche) ; ligne rouge et avertissement de la vue RTOS, `tasks()`.
  Tâche suivie (`core/rtos/focus.py`, `TaskFocus`, jalon 30) : registres de la tâche suspendue
  écrits dans le cœur arrêté (MI brut `-data-write-register-values`, puis `flushregs`) et
  laissés là jusqu'à la reprise : vues, Watch, locales, `eval` la voient. Restauration
  (`Session.add_context_restorer`) en tête des resume hooks et avant reset, programmation,
  `target_calls`, déconnexion ; pc et sp relus, un échec refuse la reprise. Tant qu'elle est
  chargée, `register_owner` refuse `write_register` / `set_var("$…")`, `task_sp()` rend la PSP
  réelle et `rtosmod.task_context` passe par `focus.real()`. Suivi d'un arrêt à l'autre
  (`ensure`, une fois par `stop_count`, avant le rafraîchissement des vues) : courante → rien
  chargé ; disparue → suivi levé, dit (`note`). Frame choisie = la première hors du noyau
  (`kernel_dirs` : répertoire de `KERNEL_SOURCES` de chaque module, N niveaux au-dessus ;
  sans source = noyau). `follow_task`, `in_task` (API), paramètre `task` des outils MCP
  `backtrace` / `registers` / `evaluate`, portées Locales / Registres des frames de tâche du DAP ;
  vue RTOS : double-clic ou menu « Suivre cette tâche », `App.follow_label`.
  OpenOCD `--rtos` : contexte quand même le nôtre (OpenOCD 0.12 relit faux r4-r11 de RIOT, tout
  ThreadX v6, le sp de Zephyr à FPU partagée), écrit dans le thread de l'arrêt
  (`Session.select_core_thread`, `on_core_thread` : seul thread aux registres du cœur ; une
  écriture de registre y va au cœur quel que soit le thread), thread choisi avant remis.
  `-data-list-register-values` rend les valeurs **déroulées de la frame choisie** :
  `read_registers_raw` lit toujours la frame 0 (`--thread T --frame 0`), sinon les « registres
  réels » gardés seraient ceux d'une appelante. Reprise d'une tâche (`go_task(tâche, frame=k)`,
  `resume_target`, MCP `go` avec `task`, menu « Go jusqu'à sa reprise ») : breakpoint masqué
  (`Session._hidden_break`, matériel si le FPB l'atteint ; `go_break` : retiré à la reprise
  suivante) au pc de la frame k, condition `current_expr == bloc de contrôle` (et `$sp >=` celui
  de la frame pour k ≥ 1). Un pas sur la tâche suivie suspendue (`Session._task_step` →
  `TaskFocus.step`) : Go jusqu'à sa reprise dans la frame choisie (ou la première hors du noyau),
  puis `-exec-next` / `-exec-step` pour finir la ligne ; Finish : l'appelante ; Step.asm : frame
  0 ; une seule reprise vue de l'extérieur (`Session.run_to`, `_looping`), annoncée par
  `Session.say` (flux « action »). Fonction développée en ligne dans son appelante (même pc :
  `vPortSetBASEPRI` dans `vPortExitCritical`, `focus.inlined_into`) : `go_task(frame=k)` refusé
  (le retour n'a pas d'adresse fixe) ; Finish va au pc commun puis `-exec-finish` décidé à
  l'arrivée (`run_to(then=fonction)` : rien si gdb montre déjà l'appelante). DAP : un pas sur le fil d'une tâche fait de même, suivi levé
  avant la reprise (`keep=False`). `next` de gdb sur un appel bloquant de la tâche courante reste
  dans la tâche (identifiant de frame = sp) : vérifié pour les quatre RTOS.
  Contexte FPU (EXC_RETURN.FType = 0) : s0-s15 et FPSCR dans le cadre matériel étendu, s16-s31
  rangés par le RTOS (`freertos.fpu_registers`, contenu brut) ; chargés par `TaskFocus` comme
  le reste. Démos M4F sous QEMU `mps2-an386` (`*-m4f.elf`, FreeRTOS par le port ARM_CM7 r0p1 de
  `examples/nucleo-f746`, ThreadX par cortex_m3/gnu compilé avec la FPU, Zephyr par
  CONFIG_FPU_SHARING) : tâche `fpu` (`examples/common/gdbtrace_fpu.c`, s16-s31 chargés en
  assembleur autour de l'appel bloquant `gdbtrace_fpu_blocking`) ; `conftest.check_fpu_task` compare
  le contexte lu au relevé fait quand elle tournait, puis à celui que le RTOS remet (`go_task`).
  RIOT : mémoire synthétique sous QEMU (pas de carte RIOT à FPU), thread `fpu` sur la F446
  (`MODULE_CORTEXM_FPU`, test sur carte).
  - RIOT (`riot.py`, démo `examples/riot` sur micro:bit, Cortex-M0 ; picolibc si la chaîne n'a pas
    `nano.specs` : Debian n'a plus de newlib pour `arm-none-eabi`) : `sched_threads[pid]` →
    `thread_t` (pid contrôlé), `sched_active_thread` (NULL : `sched_arch_idle`, pas de thread
    idle) ; pile de `stack_start` au `thread_t` (placé en haut), motif de DEVELHELP (chaque mot =
    son adresse) ; contexte sous `thread_t.sp` : r8-r11, r4-r7 (ARMv6-M) ou r4-r11 (+ s16-s31),
    EXC_RETURN, cadre matériel ; mutex globaux listés par gdb (`info variables -t ^mutex_t$`),
    leurs files d'attente parcourues (`rq_entry`), `owner` avec `core_mutex_priority_inheritance` ;
    file de messages de chaque thread (`msg_init_queue`). Démo : `ztimer_no_periph_rtt` (QEMU
    microbit n'émule pas le RTC du nRF51), crochet `sched_register_cb` → `gdbtrace_task_log`
    horodaté en µs, fréquence déclarée par `gdbtrace_task_log_hz` (`TaskLogReader.hz`,
    `TraceManager.task_clock_label`). Une fonction retirée par `--gc-sections` garde sa DWARF à
    l'adresse 0 : gdb la donne parfois pour un code voisin (frame intermédiaire mal nommée).
  - ThreadX (`threadx.py`, démo `examples/threadx`, noyau v6.4.2 sans `txe_*`, port
    cortex_m3/gnu) : listes circulaires des créés (`_tx_<sorte>_created_ptr` / `_count`),
    identifiants contrôlés (« THRD »…) ; `tx_thread_suspend_control_block` = objet attendu ;
    `_tx_thread_current_ptr` NULL quand l'ordonnanceur attend ; états = constantes de tx_api.h ;
    piles à 0xEF ; objets : queues, sémaphores, mutex (détenteur), drapeaux, pools ; contexte
    sous `tx_thread_stack_ptr` : EXC_RETURN, s16-s31 (FPU), r4-r11, cadre matériel ; frame sous
    `_tx_thread_shell_entry` retirée. `tx_thread_stack_highest_ptr` (TX_ENABLE_STACK_CHECKING)
    n'est que le SP le plus bas vu avant PendSV : la marque au motif 0xEF descend plus bas.
    Démo : `TX_ENABLE_EXECUTION_CHANGE_NOTIFY` (`_tx_execution_thread_enter` → ITM 31 et
    `gdbtrace_task_log`, cycles, `gdbtrace_task_log_hz` = 25 MHz), SysTick et
    `_tx_initialize_low_level` en C.
  - Zephyr (`zephyr.py`, démo `examples/zephyr`, sources dans `.cache/zephyr`) : il faut
    CONFIG_THREAD_MONITOR (`_kernel.threads`, `next_thread` ; sans lui : dit), NAME,
    STACK_INFO, INIT_STACKS (0xAA) ; `_kernel.cpus[0].current` (le thread idle quand le cœur
    dort) ; états = bits de `base.thread_state` ; `base.pended_on` = file d'attente de l'objet ;
    objets statiques par les sections itérables (`_k_sem_list_start`…, nommés par leur symbole) :
    sémaphores, mutex (détenteur), files de messages ; registres d'un thread suspendu dans
    `callee_saved` (r4-r11, psp), cadre matériel à psp, s16-s31 dans `arch.preempt_float`
    (FPU_SHARING, cadre FPU d'après `arch.mode_exc_return`). Démo : CONFIG_TRACING_USER
    (`sys_trace_thread_switched_in_user` → `gdbtrace_task_log`, `k_cycle_get_32`). Une fonction
    sans DWARF (assembleur) en bas de la flash peut y porter le nom d'une fonction retirée par
    `--gc-sections` (`inplace_realloc`) : reconnaître une frame par son adresse.
- Caches L1 (`core/caches.py`, jalon 28 ; M7, M55, M85 d'après CPUID, jamais lus ailleurs :
  zone réservée de l'ARMv6-M) : géométrie par CSSELR → CCSIDR (écriture sondée comme
  MPU_RNR), CCR ; maintenance (ICIALLU, DC*SW par set/voie, DC*MVAC par ligne). Mesuré sur la
  F746 (OpenOCD) et la N6 (ST-LINK) : la sonde **voit** le D-cache (ligne sale lue juste ; jetée
  sans nettoyage, la RAM montre une autre valeur) et ses écritures arrivent en mémoire ; l'I-cache,
  lui, n'est pas cohérent. Rien n'est donc nettoyé à l'arrêt ; `CacheController` (posé par
  `ScriptAPI`) nettoie et invalide les lignes visées avant une écriture du débogueur
  (`Session.add_write_hook`), et à la reprise les lignes écrites par gdb lui-même
  (`=memory-changed` → `Session.changed_ranges` ; invalidées seulement si tout le D-cache a été
  nettoyé pendant l'arrêt), puis invalide l'I-cache. Écritures de maintenance groupées par le
  port TCL d'OpenOCD, sinon une par une par gdb. Lignes : M55 seulement (DCADCLR /
  DCADCRR…, TRM r0p2 §4.11). Firmwares F746 / N6 : caches actifs, données hors cache (DTCM ;
  RAM de la N6 en écriture immédiate par la MPU), `cache_probe` réécrite à chaque tick en
  écriture différée (`examples/common/gdbtrace_cache.c`, `boards.cache_passes`). Caches actifs,
  la démo de la N6 fait écrire ~660 Ko/s à l'ETR (~170 sans eux), plus que le relais ne lit en
  marche (~570 Ko/s, paquets `m` de 4 Ko ; 16 Ko coupe ST-LINK_gdbserver) : le test de lecture
  en continu coupe les caches (CCR).
- Option bytes STM32 (`core/optionbytes.py`, jalon 28) : famille par DBGMCU_IDCODE (CPUID
  choisit l'adresse) ; F0 (FLASH_OBR, WRPR ; zone 0x1FFFF800 effacée puis demi-mots, complément
  par le matériel, RDP réécrit à 0xAA), G0x0 (FLASH_OPTR sans BOR, WRP1AR/BR, OPTSTRT), F446 et
  F74x (FLASH_OPTCR, OPTCR1 : BOOT_ADD), d'après RM0091 / RM0454 / RM0390 / RM0385. Écriture
  des seuls champs sûrs (`Field.safe`), jamais RDP, rien hors du niveau 0, ni SPRMOD (PCROP) ni
  la double banque ; `confirm=True` ; chargement par OBL_LAUNCH (F0, G0) ou reset (F4, F7),
  relu et comparé. N6 : OTP du BSEC, dit. Sur carte : lecture, écriture d'un champ inoffensif
  seulement avec `GDBTRACE_OB_WRITE=1` (`boards.option_bytes_passes` : remis même en cas
  d'échec ; passé sur la F446, la F746 et la F072). Après OBL_LAUNCH, OpenOCD refuse le premier
  « reset halt » (puce redémarrée sous lui) : `option_bytes_set` le refait.
- Puces (jalon 22) :
  - Tables ROM CoreSight (`trace/coresight.py`, `TraceManager.discover` à la connexion, chemins
    GUI et batch) : composants nommés par DEVARCH, pièce ARM (JEP106 0x23B) ou DEVTYPE ;
    `detect_etm` prend la version de l'ETM listé ; table sans ETM → `no_etm_reason`,
    `_require_etm` (pas de table, QEMU : rien ne change). `trace/mtb.py` réexporte le parcours.
  - MPU (`core/mpu.py`) : RNR écrit puis restauré ; écriture ignorée (QEMU 8.2) → régions
    lisibles sans elle (alias A1..A3 en ARMv8-M), dit ; `fault._mpu_cause` (MemManage).
  - Chargeur de flash (`core/flashalgo.py`) : FLM (PrgCode/PrgData, r9 = données) et `.stldr`
    (segments à leur adresse ; sans Read, relu après Init, qui remet la mémoire en mode mappé) appelés par `Session.target_calls` (r0-r3, r9, sp, lr = BKPT de
    retour + breakpoint masqué, matériel si le FPB l'atteint : `_hw_breakpoint_reaches`, FPB rév. 1
    des M3/M4 et BPU des M0/M0+ sous 0x20000000 seulement, sinon logiciel ; PRIMASK à 1, `_looping` : ni événement ni resume
    hook) ; `Session.flash_loaders` : `program`/`program_image` y envoient leur mémoire
    (`split_segments`), le reste par `load` ; posés par `build_flash_loaders` (`__main__.py`,
    avant la programmation, batch et `App.flash_loader_factory`).
  - CMSIS-Pack (`core/pack.py`) : héritage famille → variante, packs installés, fichiers
    extraits dans `~/.cache/gdbtrace/packs` ; `resolve_session` pose `args.chip` et le SVD du
    pack ; `chip_core_warning` à la connexion. `gdbtrace.chip` (pas `device` : c'est le SVD).
  - Vue Système (`views/system.py`) : onglets CoreSight, MPU (relue à chaque arrêt), Puce.
- Images et symboles ajoutés : `core/memtools.py` (HEX, S-record, binaire `f.bin@adr`, ELF par
  ses segments, outils Data.*) ; `Session.program` d'une image = `load` gdb d'un Intel HEX
  temporaire, vérifié par relecture, symboles inchangés ; `Session.add_symbols`
  (`extra_symbols`, rejoués après `-file-exec-and-symbols`) ; `SymbolTable(elf, extra)` et
  `CodeImage(elf, extra)` réunissent les ELF ajoutés (profil, trace, couverture).
- Terminal (`core/terminal.py`, `ScriptAPI.term`) : semihosting servi par le serveur sur une
  socket (`TcpSource` : QEMU `-semihosting-config target=native,chardev`, OpenOCD
  `arm semihosting_redirect tcp`) ; RTT (`RttChannel`) lu par le canal mémoire en marche s'il
  écrit (`LiveMemory.can_write` : OpenOCD TCL, relais ST-LINK ; pas QMP), par gdb à l'arrêt.
  `setup_terminal` (`__main__.py`), commun aux deux chemins comme `setup_trace`.
- Programme natif PIE : les adresses de `SymbolTable` (ELF) ne sont pas celles de l'exécution
  (relocation) ; demander l'adresse à gdb (`address_of_expr`). La trace ETM et le Cortex-M
  (SVD, RTOS, reset par vecteurs) ne s'appliquent pas (`App.native`).

### Threads et tkinter

tkinter n'est pas thread-safe. Tout ce qui vient d'un autre thread passe par
`EventPump.post(fn, …)` ; les actions longues par `pump.background(fn, then=…)` ou
`App.run_action()`. `App.safe()` / `report_error()` envoient les exceptions vers la console
et la barre d'état. Les `except Exception` larges (`# noqa: BLE001`) sont voulus : un abonné
ou un callback défaillant ne doit pas tuer un thread de travail. Un flux continu (trace en
marche) ne doit jamais poster un appel par paquet : regrouper (lignes ITM :
`TraceManager._line`, notifications ETM : `_etm_changed`) ; la pompe ne draine que 100 ms
par tour. Un fil de calcul Python prend le GIL au thread GUI : chaque appel Tk attend
ensuite l'intervalle de bascule (réduit à 0,5 ms par `App`). Donc peu d'appels Tk par rendu
(une image pour la chronologie des tâches, un seul `insert` par vue texte,
`view_base.insert_rows` pour les lignes d'un Treeview), pas de rendu
périodique d'une vue cachée (`View.shown`, `redraw_when_shown`) ; après un arrêt, `ViewManager.refresh_all`
rafraîchit tout de suite les vues à l'écran (`visible` : onglet choisi, plus tôt que `winfo_ismapped`),
les autres une par rappel de la pompe (`_refresh_later` : rien si la cible a repris ou si un
rafraîchissement plus récent suit ; attente pendant une programmation, `App.busy`) — lire une vue
cachée juste après demande de pomper ; et pas de rendu complet de
la trace tant qu'elle change (`View.trace_settling`). Le décodage ETM cède la place quand
la pompe exécute des rappels (`EventPump.busy` → `TraceManager.gui_busy`). `App.busy`
(programmation de la flash) refuse les commandes de marche. Connexion : cœur, tables ROM et
symboles sont lus dans son fil (`App.connect`, `_detect_chip`), sans appel Tk ni `safe()` ; un SVD
s'analyse fenêtre dessinée, en cédant la place (`svd.parse(pause=…)`) ; le tampon de l'ETR se lit
par blocs à l'arrêt, derrière le GUI (`EtrCapture.pause`, `TraceManager._yield_to_gui`).

### Deux chemins vers la mémoire

En all-stop, gdb ne lit rien cible en marche. D'où un motif récurrent : **cible arrêtée**, on
demande une fois à gdb la disposition (adresses, offsets DWARF, tailles, types) ; **en
marche**, on lit des octets bruts par le canal latéral (`core/live.py` : OpenOCD TCL ou
QEMU QMP) et on décode sans gdb. Appliqué par `core/live_vars.py` (Watch en direct),
`core/rtos/freertos.py` (`FreeRtosLayout.from_session` puis `snapshot(read)`) et la vue
Périphériques (SVD). `LivePoller` regroupe les lectures de toutes les vues dans un seul
thread. Pour les résolutions adresse → symbole/ligne en masse (profil, trace), utiliser
`core/symbols.py` (pyelftools) et non gdb.

### Vues

Une vue hérite de `View` (`gui/view_base.py`) : `title`, `kind` (clé du layout), `refresh()`
(thread GUI, cible arrêtée), `on_running()`, `on_disconnected()`. Détacher ou déplacer une
vue la **détruit puis la recrée** (un widget tkinter ne change pas de parent) : tout état
utile doit passer par `get_state()` / `set_state()`. Une nouvelle vue s'enregistre dans
`view_classes()` et `DEFAULT_LAYOUT` (`gui/app.py`). Hooks optionnels appelés par `App`
s'ils existent, ex. `on_svd_loaded()`, `on_recent_changed()` (`App.recent_changed`).

Commandes (`gui/commands.py`, jalon 33) : tout menu, bouton de barre et raccourci passe par le
registre `app.commands` (`Command`, identifiant **stable** : `run.go`, `view.<kind>`… ; il est
enregistré dans le layout, `raccourcis` = écarts aux défauts seulement, `commandes_recentes`).
`menu_item` porte l'accélérateur, `bind` lie par `bind_all` (rend « break ») : la classe du
widget passe avant, d'où un raccourci sans Ctrl ni Alt limité à F1-F35 (une lettre agirait
aussi dans les champs). Notation `Ctrl+Maj+P` (`parse`, `to_tk`, `from_event`). Palette
(`gui/palette.py`, Ctrl+Maj+P, `CommandPalette.current`) : commandes, récents, `@` symboles
(`symbol_rows`, sans gdb), tri par `commands.fuzzy` ; Raccourcis clavier (`gui/shortcuts.py`).
Vue `home` (Accueil, en tête du notebook « code », quittée par `attach`) : démarrer,
configurations et ELF récents, outils trouvés ; `App.open_elf` : sans session ni fabrique de
cible, lance une session aux options par défaut (sinon `program_elf`).

Vue Source (`views/code.py`, jalon 34) :
- Coloration : `gui/highlight.py` (sans Tk, C et assembleur, état « dans un /* */ » reporté
  de ligne en ligne), un seul `tag_add` par tag `syn_*`. Marge de `GUTTER` = 9 colonnes
  (colonne 0 : breakpoint, colonne 1 : couverture).
- Édition : Ctrl+F (`start_find` de la vue qui a le focus, sinon la Source), Ctrl+G.
- Navigation : `App.nav` (`NavHistory`, Alt+Gauche / Alt+Droite), empilée par
  `show_source(remember=True)` ; le suivi du PC n'empile rien.
- Définition (F12) : index DWARF `SymbolTable.definitions()`, construit en fond au premier
  usage (`definitions_ready`) ; énumérateurs au lieu de leur enum (GCC ne les place pas).
- Survol (`gui/hover.py`, `HoverController` de chaque vue de code) : jamais rien qui puisse
  changer la cible (pas d'appel, d'affectation, de ++ : `expression_at`, `safe_expression`).
  Cible arrêtée : gdb dans un fil ; en marche : les globales par le canal mémoire. Jeton
  contre les réponses tardives ; `on_running` l'efface.
- Menu contextuel (`_CodeMenu`, clic droit, Maj+F10) : entrées sur `cursor_location()`
  ({file, line} ou {addr}) ; Go jusqu'ici = `Session.go_break(lieu)` (breakpoint masqué sur
  toutes les adresses de la ligne).
- Marge (`App.source_margin` : Rien, Couverture, Exécutions, Profil) : `coverage_in_source`
  en est une propriété (case de la vue Couverture). Comptes par `CoverageDB.line_hits` /
  `instr_hits` et `Profile.line_shares`. Notes de fin de ligne (tag `note`, posées et
  retirées par un seul `tk.eval`) : lire une ligne par `self.lines`, jamais dans le widget.

Thème (`gui/theme.py`, jalon 32) : ttkbootstrap (`AVAILABLE`), racine `theme.make_root` (une
`ttkbootstrap.App`), famille et clair / sombre au menu Affichage et au bouton soleil / lune,
mémorisés dans le layout (`"theme"`). **Aucune couleur en dur dans une vue** : jetons de
`app.palette` (`Palette`, tirée des couleurs du thème ; encres ramenées à 4,5:1 sur les zones
de texte, le fond, la ligne courante et un résultat de recherche par `legible_on`, texte
ordinaire d'un fond teinté par `Palette.on` ; coloration `syn_*` lisible aussi sur
`cursor_bg`, `bp_bg` ; chaleur `heat`), posés dans `View.apply_theme(p)`
(appelé à l'ouverture et à chaque bascule ; `super()` pour les tags communs des Treeview,
`TREE_TAGS`). Graphiques (Timing, Temps des tâches, Variables tracées) : `app.chart`, palette
catégorielle de référence claire ou sombre ; une entité garde son numéro de slot, pas une
couleur. Widgets tk par `theme.Text` / `Listbox` / `Menu` / `Toplevel` (ce dernier prend le
maître en premier, comme tk), badges par `theme.badge` / `set_badge` (jeton de surface
`@danger`…, jamais `-inverse`, déprécié), boutons par `theme.button`. Les widgets `ttk`
simples restent permis : `_build_base_styles` construit leurs styles de base à chaque thème
(ttkbootstrap ne le fait qu'à la création d'un de ses widgets : Treeview blanc en sombre
sinon). Boîtes de dialogue par `gui/dialogs.py` (`Dialog` au contrat de
`simpledialog.Dialog`, `ask_string`, `ask_yes_no_cancel`…), jamais `simpledialog` ni
`messagebox` ; `Dialog.current` pour les piloter dans les tests. Fichiers par
`gui/filedialog.py` (jalon 33, mêmes fonctions que `tkinter.filedialog`, jamais celui-ci ;
`RECENT_DIRS` dans le layout) ; dans les tests, une touche générée vers une boîte demande
`focus_force()` d'abord. Sans ttkbootstrap : « clam », palette d'avant (`FALLBACK`), boutons à libellés
(`tests/test_theme.py`, sous-processus). `Style` de ttkbootstrap : singleton lié à la première
racine ; une `tk.Tk` détruite le laisse périmé (`reset_if_stale`, `release` à `App.quit`).

### Trace

`TraceManager` (`trace/manager.py`) possède les captures SWO et ETM, sans dépendre de la
GUI (aussi utilisé en batch ; `post` rappelle dans le bon thread).

- SWO : source TCP/fichier → `TraceSession` → déformateur TPIU (`tpiu.py`) → `ItmDecoder`
  (`itm.py`) → abonnés (texte ITM, profil, stats d'exceptions). Sur un port parallèle
  formaté, l'ID 1 va à l'ITM et l'ID 2 à l'ETM. Le TPIU d'un M4 n'émet sa synchro complète
  qu'au démarrage et à l'arrêt : sans elle (capture connectée après, octets perdus), le
  déformateur cherche l'alignement dans les données (ID de flux, puis erreurs ITM de chaque
  décalage, `TraceSession._itm_errors`), fenêtre par fenêtre de 64 trames : une synchro complète
  ne compte que dans la fenêtre jugée, pour que le résultat ne dépende pas du découpage des
  octets reçus (une capture relue par gros morceaux doit redonner la trace vue en direct) ;
  rien ne se distingue : quatre fenêtres parcourues à la recherche de la synchro seule.
- Débit : un SWO saturé (2 Mbit/s, ETM-M7) arrive plus vite que le Python ne décode l'ETM.
  `TcpSwoSource` lit la socket dans un fil et décode dans un autre (sinon OpenOCD, monothread,
  se bloque en écrivant : lectures en direct en échec, SWO perdu, ITM corrompu) ; l'ETM a son
  propre fil de décodage (`TraceManager._etm_loop`) pour que l'ITM reste en direct. Les
  retards sont affichés (`status()`, `trace_status()`), `wait_etm()` attend la fin. Le flot
  ETMv4 mémorise les blocs de code et compte la couverture par bloc (`take_counts`) :
  rien ne doit parcourir les instructions une à une en Python sur ce chemin.
- Trace de données (`trace/datatrace.py`) : comparateurs du DWT (FUNCTION 0xD/0xC/0x2, +PC
  0xF/0xE/0x3) programmés par `TraceManager.trace_variable` (cible arrêtée, pris par le haut,
  partagés avec le filtre ETMv3 et celui du M55 : `EtmConfig.dwt_reserved` / `dwt_used`) ;
  `DataTraceSink`
  (abonné ITM) range les paquets en échantillons typés par variable ; vue `vartrace`.
- Temps par tâche (`trace/tasktrace.py`) : le firmware écrit le TCB entrant sur le port ITM 31
  (`traceTASK_SWITCHED_IN`, démo FreeRTOS) ; `TaskTraceSink` en tire tranches, brut/net (trace
  des exceptions du DWT) ; noms relus dans les TCB à l'affichage (`namer`), jamais depuis le
  fil de capture ; vue `tasktime`. Sans capture SWO (et sur un M0/M0+), le même crochet remplit
  l'anneau `gdbtrace_task_log` (horodatage SysTick + ticks, `main.c`) : `TaskLogReader` lit les
  seules entrées nouvelles (LivePoller en marche, gdb à l'arrêt), compte les pertes, déroule
  les horodatages 32 bits ; `TraceManager.task_log_active` : jamais avec l'ITM (mesure remise à
  zéro quand l'ITM prend le relais). Après un reset ou une programmation (`STALE_STOPS` : arrêt
  « programmed »/« reset », ou dernier arrêt de la session à l'attache), l'anneau en RAM est celui
  de l'exécution précédente et ses TCB n'en sont plus (RP2350 : image passée par la RAM, octets du
  code lus comme noms) : `TaskLogReader.forget` à la lecture suivante, au plus tard dans le resume
  hook ; redémarrage vu par un compte qui recule ou une dernière entrée changée (`_mark`) ; pertes et
  noms (`TaskTraceSink.reset`) remis à zéro avec la mesure.
- Trace par tâche (`trace/tasksegments.py`, jalon 31) : un seul écrivain du journal dans toutes
  les démos, `gdbtrace_task_log_write(tcb, ts)` (`examples/common/gdbtrace_task_log.{c,h}`,
  `noinline, used`, ITM 31 là où il existe ; un autre : `--task-hook`) ; inactif journalisé avec
  le bloc 0, « (inactif) » (RIOT `sched_arch_idle`, ThreadX attente de l'ordonnanceur). Le
  journal est **toujours** lu (`poll_task_log` → `task_switches`, versé au temps des tâches sans
  capture SWO seulement), en marche par le LivePoller tant qu'une trace d'instructions est
  active (l'anneau ne doit pas tourner entre deux lectures). Le n-ième appel tracé de
  l'écrivain = la n-ième entrée : alignement depuis l'arrêt (`segment`), la dernière entrée
  doit être la tâche courante (`current_expr`), sinon refus dit ; avant le dernier `TraceGap`
  ou au-delà des entrées lues : « ? » ; avant la première entrée : « — » ; la tâche change à
  l'appel de l'écrivain ; une écriture inachevée à l'arrêt prend la tâche courante. Positions
  absolues (`events_total - len(history) + i`), index de Trace.List = position − `total`.
  Calculé à l'arrêt sur l'historique (`TraceManager.task_segments`, en cache), jamais sur le
  chemin de décodage. MTB : une fenêtre qui a tourné commence par un `TraceGap`
  (`mtb_capture.with_gap`), sinon les appels de deux fenêtres se comptent ensemble. Temps
  d'une tâche : ses segments versés morceau par morceau à `TimingAnalyzer` (`start`, `feed`
  avec `base` = index du listing, `finish`), cycles mesurés répartis sur **toute** la trace avant la découpe
  (`TaskSegments.measured`, `timing.measured_in_place` : une `CycleMark` couvre un groupe qui
  peut chevaucher deux tâches) ; règle de l'analyseur : un `ExcReturn` sans
  exception ouverte ferme les fonctions en cours comme partielles (elles étaient au
  gestionnaire). Couverture d'une tâche : `CoverageDB.derived()` (historique gardé seulement).
  API `task=` (`trace_list`, `trace_find`, `trace_export`, `timing`, `call_tree`,
  `distribution`, `coverage`, `cov.*`), `trace_tasks()`, MCP idem ; vues Trace, Timing,
  Couverture : liste « Tâche » (`views/trace.py` : `task_segments_of`, thread GUI sans attente,
  `etm_settled()`) ; colonne « tâche » **dernière** des valeurs du Treeview, montrée en tête
  par `displaycolumns` ; Temps des tâches : double-clic → la tranche dans la vue Trace (même
  numéro d'entrée : `TaskSlice.seq` = `TaskSegment.seq`). Sur carte : `boards.task_trace_passes`
  (F746, N6). FreeRTOS RISC-V : pile de `hog` à 320 mots (six cadres de `deep_work` et le
  contexte de 31 mots débordent 256 sous `--etm-sim`).
- Trace sur disque (`trace/record.py`) : `TraceManager.set_record` (`--trace-record`, posé par
  `setup_trace` avant les captures) ; `TraceRecorder` reçoit les octets bruts
  (`TraceSession.raw_tap` : SWO, TPIU) ou le flux ETM de l'ETR (`_etm_feed`, `_etm_recorder`),
  plus les trous ; index `FICHIER.idx` (JSON par ligne : en-tête, positions horodatées, points
  de synchronisation, trous, fin). `FICHIER` porte toujours l'ETM : l'ITM seul sur le SWO,
  démarré avant l'ETR (N6), passe dans le compagnon `FICHIER.itm` (`TraceRecorder.move`),
  relu aussi. La pagination redécode par une `TraceSession`, comme la relecture : son
  déformateur retrouve l'alignement TPIU par les erreurs ITM (`scorer`, rebranché au retour
  d'un point). `--trace-file` d'un fichier indexé : `replay_recording` →
  `RecordingSource`, qui décode l'ETM **dans son fil** (`_start(..., etm_sink=False)`) pour que
  les points de reprise (`FICHIER.points` : octet, `EtmTrace.events_total`, état des décodeurs
  picklé sans l'image ni les caches de `Etm4Flow`, rappels retirés) tombent sur l'octet exact ;
  `RecordedTrace.events/rows` repartent du dernier point (`trace_list(start=…)`). Couverture
  cumulée et timing de toute la trace au fil du décodage (`EtmTrace.stream_timing_on`,
  `timing_result()`, pris par `gdbtrace.timing()` et la vue Timing) : `TimingAnalyzer` se
  nourrit par morceaux (`start`, `feed`, `finish`, `snapshot` ; positions absolues ; un segment
  entre deux `CycleMark` attend la seconde), `analyze(liste)` en est le cas d'une seule liste.
- JUnit (`core/junit.py`, `--junit`, clé `script.junit`) : le script, puis ses `test_*`
  (définies dans le script) en cas ; `ScriptAPI.check` ; en `--batch`, code 1 si un cas ou un
  `check` échoue. `script` d'une configuration : un chemin, ou une section (`fichier`, `junit`).
- SNOOPer (`core/snooper.py`, `TraceManager.snoop`) : variables lues à période fixe par le canal
  mémoire (`TraceManager.live`, posé par l'App et le batch), son propre fil (le LivePoller est à
  200 ms), versées dans le `DataTraceSink` comme `TracedVar` de numéro **négatif** (jamais un
  comparateur du DWT : `untrace_variable` les ignore), horloge de l'hôte ; vue `vartrace`
  (source « échantillonné », par défaut sans ITM ou sans capture SWO).
- Compteurs (`core/counters.py`, `ScriptAPI._counters`, vue `counters`) : armés à la demande
  (les compteurs du DWT émettent des paquets de débordement sur le SWO), lus au départ (resume
  hook, après le chrono) et à l'arrêt, jamais remis à zéro (DWT_CYCCNT sert au chrono) ;
  compteurs de 8 bits rattrapés par `EventCounterTally` (abonné ITM du `TraceManager`) pendant
  une capture, sinon « modulo 256 » ; PMU de l'ARMv8.1-M (M55 : 8 × 16 bits chaînés par paires,
  PMU_CCNTR = DWT_CYCCNT, PMU et compteurs de profil du DWT exclusifs) préférée au DWT.
- Chrono (`core/chrono.py`, posé par `ScriptAPI`) : resume hook au départ, mesure à l'arrêt
  visible (une par `Session.stop_count`) ; SysTick + compteur de ticks (`xTickCount`,
  `uwTick`, `ICSR.PENDSTSET`) sur un ARMv6-M ou sous QEMU, `DWT_CYCCNT` au-delà ; les arrêts
  internes ne passent pas par les hooks ; reset / programmation / connexion l'invalident.
- ETM (`trace/etm/`) : `etm3.py` (paquets ETMv3.5) → `flow.py` (reconstruction avec
  `image.py`, classification Thumb-2 par capstone ; chaque fonction est balayée d'un seul
  tenant pour connaître la condition des instructions d'un bloc IT — `bxeq lr` décodé seul
  paraît inconditionnel ; `Instr.op` = mnémonique sans condition) → `trace.py` (historique, couverture,
  appels). Les événements `Step` / `ExcEntry` / `ExcReturn` portent des cycles mesurés
  (cycle-accurate) ou estimés par `cycles.py` ; `trace/timing.py` en tire le temps brut/net
  par fonction et par exception (vue Timing), et par chemin d'appel (`_Frame.path` fixé à
  l'empilement, une exception est une racine ; `TimingResult.tree`, plafonds `MAX_DEPTH` et
  `max_nodes` → nœud « … » ; invariant : somme des nets de l'arbre = somme des nets par
  fonction). Exceptions : `trace/irqstats.py` (`IrqStats` : durée sans les imbriquées, période,
  gigue, préemptions, enchaînements), remplies par `TimingAnalyzer` (`TimingResult.irq`) et par
  `ExceptionStats` (ITM, `trace/swo.py`). Distributions (`trace/distribution.py`,
  `Reservoir` : compte/min/max exacts, échantillon uniforme à graine fixe, plus grandes valeurs
  avec leur position) : `TimingResult.durations` (brut de chaque appel complet, position =
  index du listing, marques de cycles comptées), tranches de `TaskTraceSink`, valeurs d'une
  variable tracée ; onglet Distribution, `gdbtrace.distribution()`, outil MCP ; la vue Trace
  va à une position (`TraceView.goto_index`, fenêtre `offset`). `listing.py` : les lignes de Trace.List
  (`TraceRow`), communes à la vue, à `trace_list`/`trace_find`/`trace_export` et au MCP ;
  `find_rows` (adresse, entrées de fonction, exceptions, texte), export CSV.
- ETMv4 (Cortex-M7, Cortex-M55) : `etm4.py` (paquets) → `flow4.py` (file de spéculation,
  parcours du code entre points de passage) ; `encoder4.py` pour les tests et l'ETM simulé.
  MAXSPEC (TRCIDR8 : M7 1, M55 0) et COMMOPT (TRCIDR0) passent au décodeur
  (`EtmTrace.set_max_spec`). Cycle-accurate ETMv4 : les paquets Cycle Count prennent place
  dans la file comme les adresses et deviennent des marques `CycleMark` (cycles mesurés depuis
  la précédente), l'horodatage des `TimeMark` ; `timing.measured_cycles` ramène les cycles
  estimés de chaque segment à la mesure. Tout consommateur d'événements doit laisser passer
  ces marques (`qemu_log.MARKS`) : ce ne sont pas des instructions. Filtre d'un ETMv4 sans
  comparateur d'adresse (M55 : TRCIDR4.NUMACPAIRS 0, NUMPC 8) : `EtmConfig._etm4_dwt_filter`,
  comparateurs du DWT en adresse d'instruction / limite, action « déclencheur », lus comme
  entrées de l'ETM (ressource TRCRSCTLR2 des deux entrées d'une paire, TRCVIPCSSCTLR pour
  start / stop) ; un filtre retiré coupe ses comparateurs. Image
  ARMv8-M (`CodeImage.arch`, Tag_CPU_arch de l'ELF) : capstone en mode V8, et `decode_v8m`
  avant capstone pour les boucles à faible coût (LE = branchement conditionnel arrière, WLS
  avant ; DLS/LCTP ordinaires), BXNS/BLXNS, CLRM ; une instruction illisible (Helium) y
  est ordinaire, de la taille de son encodage. Le balayage des blocs IT continue après une
  instruction que capstone ne lit pas. BF* (`image.branch_future` : point de branchement, cible,
  appel ; encodages vérifiés sur ceux de l'assembleur GNU) : instructions ordinaires sauf si
  TRCIDR0.BF (`EtmTrace.branch_future`, lu par `detect_etm`, passé comme `commit_opt1` jusqu'aux
  relectures) ; alors, d'après la spécification ETMv4.5, point de passage (E : branche implicite
  armée, `Etm4Flow.bf_info`), branche implicite = point de passage au point de branchement
  (`_implicit_branch`, parcours sans cache), désarmée par Branch Future Flush (0x00 0x07), un
  branchement pris, une exception, un retour, Trace On. M55 de la N6 : TRCIDR0.BF = 0, le cœur
  exécute les replis (`lob_branch_future`, test sur carte) ; TRCIDR0.BF = 1 : traces construites
  seulement (`tests/test_etm4.py`), OpenCSD ne les connaît pas.
- Cœur (`TraceManager.detect_core`, CPUID, à la connexion, chemins GUI et batch) : un
  ARMv6-M (M0/M0+) n'a ni ITM, ni SWO, ni ETM ; `_require_itm` refuse toute capture en le
  disant (`setup_error`), `no_trace_reason()` s'affiche dans les vues ITM, Trace, Couverture,
  Variables tracées, Temps des tâches ; `DWT_PCSR` (profil Live) existe sur le M0+ du G0.
  FreeRTOS ARM_CM0 depuis V11.3 : EXC_RETURN puis r4-r11 sur la pile (`port == "CM0"`,
  `vRestoreContextOfFirstTask` + CPUID) ; même symbole hors ARMv6-M : ports ARMv8-M sans TrustZone
  (ARM_CM33_NTZ, ARM_CM55_NTZ ; `port == "V8M"`) : PSPLIM, EXC_RETURN, r4-r11, s16-s31 si
  EXC_RETURN.FType = 0, cadre matériel (PSPLIM jamais écrit dans le cœur). Avant : lu comme CM3 (N6,
  RP2350 faux). La frame factice de fin de tâche se retire par
  l'adresse de `prvTaskExitError` (gdb la nomme d'après la fonction qui la précède).
  Modèle de cycles par cœur (`etm/cycles.py`, `CycleModel`, `model_for`) : M3/M4 pour les
  décodeurs ETM (inchangé), M0 / M0+ (tables des TRM ARM) pour la MTB réelle (M0+) ou simulée
  (QEMU microbit : M0), choisi par `TraceManager._apply_cycle_model` d'après `detect_core`.
- Puce (`trace/chips.py`, reconnue par DBGMCU_IDCODE) : SWO hors du TPIU du cœur (N6 :
  composant SWO CoreSight, horloge cœur/8, `SwoConfig.chip`), horloges de trace, chaîne
  funnel/ETF/ETR. `trace/tmc.py` (`EtrCapture`, `TraceManager.start_etm_tmc`) : ETM écrit en
  RAM par l'ETR ; lu en continu par le canal live (`poll`, fil `etr-stream` arrêté avant la
  lecture du reste à l'arrêt ; écriture qui rattrape la lecture = zone jetée, `_ETM_GAP`),
  sinon à l'arrêt (cycle-accurate, `--etr-at-stop` : ETM coupé, ETF/ETR vidés) ; relancé à
  chaque reprise
  (attributs RIF du maître AXI et horloges réécrits : un reset système les efface) ; décodé
  par le fil ETM, un tampon plein = un `_GAP` dans la file. RP2350 (`trace/rpfifo.py`,
  `FifoCapture`, choisie par `start_etm_tmc` quand `chip.capture`) : pas d'ETR ni de SWO ; le
  TPIU (port de 32 bits) alimente une FIFO de capture que le canal DMA 15 vide en anneau dans
  `__trace_buffer__` du firmware ; à l'arrêt ETM coupés, TPIU vidé, anneau lu, flux séparés par
  ID (`last_streams`, `_feed_core_streams` : chaque cœur à son décodeur, `_ETM_GAP` si l'anneau
  a tourné ou si le cœur tournait). Port de trace parallèle (`trace/rpprobe.py`, `PinCapture`,
  `--etm-port probe`, `start_etm_tmc(probe=…, width=…)`) : capturé par une sonde debugprobe (RP2350,
  PIO + DMA, interface USB à part, `UsbProbe`) ; formateur en mode continu (pas de TRACECTL :
  `RpCapture._formatter`, formateur arrêté avant de changer EnFCont ; un reset ne remet pas le TPIU,
  la FIFO de capture retire un mode continu laissé) ; la sonde jette les mots de repos, l'hôte les
  demi-synchros du milieu des trames (`strip_half_syncs`, grille de 16 bits ; 0xFFFF → synchro
  complète) ; calibrage du délai d'échantillonnage, différé tant que le pc est dans la ROM de démarrage
  (après `--program`), refait à la reprise si TPIU **ou** pads remis (le Pico SDK remet les pads, pas
  le TPIU) ; exécution partie de la ROM = perdue (`_started`) ; broches menées seulement pendant la
  capture (`_pins`, crochet de déconnexion), 2 mA : le port qui bat perturbe le SWD des fils volants.
  Entrées du funnel (mesurées) : 0/1 ITM/ETM du cœur 0, 2/3
  ceux du cœur 1, cœur lu dans SIO.CPUID ; **deux au plus** (trois débordent toujours) : l'ITM
  cède la place, dit. ITM sans SYNCENA sur une telle puce (`SwoConfig`) : les paquets de synchro
  font déborder la FIFO. Autre cœur qui tourne sans CTI armé (Go du cœur affiché seul) :
  `_route_cores` (à chaque reprise) le laisse hors du funnel pour l'exécution (`left_out`, dit par
  `describe`), funnel réécrit seulement s'il change, et avant que le port de la sonde ne batte (chaque
  accès SWD en plus fait échouer des sessions) ; `_program` garde ce choix (`_funnel(self.left_out)`).
  `FifoItmSource` (source `partial` : le journal des tâches reste versé)
  reçoit l'ITM à chaque arrêt, paquet entamé oublié à chaque exécution. `setup` fait un cycle à
  vide (`_prime`) : une trame laissée par une session finie cible en marche ne sort qu'au premier
  relâchement de la FIFO ; `restart` vide le TPIU avant de la relâcher. Le Pico SDK remet le DMA
  à zéro au démarrage : l'exécution qui suit un reset est `lost` (dite), la programmation refaite.
  Trace de données sur un DWT
  ARMv8-M (`dwt_is_v8m`) : MATCH/ACTION/DATAVSIZE, pas de MASK. ITM : une page de ports
  au-delà de `ItmDecoder.max_page` (0 : 32 ports) est un octet perdu, ignorée.
  `EtmTrace(version=…)` choisit v3 ou v4 ; `TraceManager.detect_etm()` lit TRCIDR1 (sous
  QEMU : CPUID, M7 → v4) après la connexion, et `configure_etm()` suit `EtmConfig.version`.
- Filtre (`etm/filter.py`, `EtmConfig.filter`, `TraceManager.set_etm_filter`) : plages et
  start/stop ; ETMv4 par ses comparateurs d'adresse, ETMv3 par ceux du DWT (blocs alignés,
  `effective_filter()`). Une reprise de la trace est un événement `TraceGap` (I-sync raison
  1/2, Trace On) que tout consommateur d'événements doit traiter ; celle qui suit une simple
  reprise après arrêt est retirée par `EtmTrace.resumed()`. L'ETM simulé applique le filtre
  effectif au chemin QEMU (`EtmFilter.apply`) ; la couverture se limite aux plages (`scope`).
  ETMv3 matériel : l'événement du DWT a une instruction de retard, la trace se coupe et
  reprend à chaque branchement ; `FlowDecoder.heal_ranges` (blocs du DWT, posés par
  `configure_etm`, jamais en simulation) comble ces trous quand le code est sans ambiguïté
  (instructions du bloc, sans branchement indirect ni condition). I-sync raison 2 =
  débordement (`overflows`), jamais comblé. Bit Cancel d'une adresse de branchement
  d'exception : la dernière instruction tracée n'a pas été exécutée ; `FlowDecoder` retient
  la dernière instruction d'un atome (`_held`) jusqu'au paquet suivant, et `flush()` l'émet en
  fin de flux (`EtmTrace.flush`, à l'arrêt, ETMv3 comme ETMv4 ; `decode()` le fait).
  Un paquet d'adresse d'un seul octet n'a pas de drapeau d'exception : son bit 6 est un bit
  d'adresse (vu sur une vraie capture d'ETM-M4, comme OpenCSD).
- Fin de trace d'un ETMv4 par SWO (`TraceManager._drain_etm_swo`, à l'arrêt) : TRCPRGCTLR à 0,
  attente d'IDLE, puis mots ITM `swo.ITM_PUSH` (retirés du flux par `TraceSession`) pour pousser
  la dernière trame du TPIU ; ETM rallumé à la reprise, qui n'attend pas la fin du vidage
  (`_drain_cut`). ETM en débordement à l'arrêt (`Etm4Flow.overflowed`) : `EtmTrace.flush` ajoute
  un `TraceGap` final, la trace par tâche est alors toute inconnue, et dite. Par SWO à 2 Mbit/s,
  la F746 à 16 MHz y tombe à la plupart des arrêts ; à 4 MHz presque jamais.
- ETMv3 programmé (`EtmConfig.apply`) : ETMCR relu, une option absente de l'ETM (cycle-accurate
  sur un ETM-M4) est retirée (`refused`, dite par `summary()`) et le décodeur refait
  (`TraceManager._rebuild_etm`) ; `--etm-stall` écrit aussi ETMFFLR (seuil FIFOFULL, nul au
  reset : sans lui, stall ne fait rien).
- ETM simulé (QEMU n'a pas d'ETM) : QEMU lancé avec `-accel tcg,one-insn-per-tb=on` ; le
  resume hook active le journal (`-d exec,nochain,int`), l'arrêt le convertit en tâche de
  fond (`qemu_log.py` → `encoder.py` → même décodeur). `TraceManager.wait_etm()` attend la
  fin de la conversion. Piège documenté dans `qemu_log.py` : une ligne « Trace » suivie de
  « Stopped execution of TB chain » désigne une instruction non exécutée.
- MTB (Cortex-M0+, `trace/mtb.py`, `trace/mtb_capture.py`) : paquets source|A /
  destination|S lus en SRAM à chaque arrêt (sonde : `MtbCapture`, tampon remis à zéro) ou
  simulés depuis le même journal QEMU (`QemuMtbSim`) ; décodés en `Step` / `ExcEntry` /
  `ExcReturn` et versés dans la même `EtmTrace` (`feed_events`). `TraceManager` gère ETM
  simulé, MTB simulée et MTB réelle sur le même cycle reprise / arrêt ; `source_label()`
  pour les vues. Validation : chemin QEMU → `mtb.encode` → `MtbDecoder` == chemin réel
  (`tests/test_mtb.py`, bare, rtos, m0). AUTOHALT : `TraceManager._intercept` /
  `_internal_stop` ; en simulation, QMP `stop` périodique et tronçons de journal convertis à
  l'arrêt visible (convertir pendant la course figerait la GUI : GIL).
- Validation sans matériel : chemin réel QEMU → encodeur → notre décodeur **et** OpenCSD
  (`tests/opencsd.py`, lister lancé dans le répertoire du snapshot : il y écrit son journal
  `.ppl`, même avec `-logstdout`) doivent retrouver exactement le même chemin. Toute modification de
  l'encodeur ou du décodeur doit garder ces tests verts (`bare` et `rtos`).

### Ajouter une fonctionnalité

Une fonctionnalité complète touche en général : le module métier (`core/` ou `trace/`), une
vue (`views/`), une méthode de `ScriptAPI` (`core/scripting.py`), une option CLI dans
`__main__.py`, la page du wiki qui en parle (`Documentations/` : cibles,
menus, options, dépannage, limites) et les tests. `__main__.py` câble la trace **deux fois**
(chemin `--batch` et chemin GUI via `App._setup_live` / `App.attach`) : garder les deux
synchronisés. Les options de capture passent par `setup_trace(args, trace, session, target,
log)` (fonction du module, commune aux deux chemins ; `log` = console dans le GUI), et l'ETM
par SWO par `TraceManager.start_etm_swo` (aussi Trace › ETM par SWO… et
`gdbtrace.etm_swo()`). Une capture qui ne démarre pas doit le dire : `setup_error` et
`trace_status()` (vues Couverture et Trace), jamais un silence.
Une option ajoutée à la ligne de commande doit marcher dans une configuration : une option de
trace s'ajoute à `TRACE_KEYS` (`core/config.py`) et à `TRACE_FIELDS` (`gui/config_dialog.py`) ;
une autre option, à sa section (`CIBLE_KEYS`, `SERVER_KEYS`…), à `from_args` et à la boîte de
dialogue ; une règle entre options va dans `validate()`, jamais directement dans `main()`.
Une méthode ajoutée à `ScriptAPI` se documente aussi dans `Documentations/Scripting.md` et,
si un agent en a l'usage, devient un outil du serveur MCP (`mcp.py`, `Documentations/Serveur-MCP.md`) ; ses
blocs `<!-- test -->` sont exécutés en `--batch` par `tests/test_docs.py` et doivent rester verts.

## Limites connues (ne pas « corriger » côté gdbtrace)

- QEMU n'émule pas le vector catch (DEMCR lu à 0 : arrêt sur faute par breakpoints) ni le
  DWT (compteurs absents : écriture de DWT_CTRL ignorée), et QMP n'écrit pas en mémoire (RTT
  lu aux arrêts). Pas de table ROM CoreSight (0xE00FF000 lu à 0). MPU et SAU : sous QEMU 8.2,
  l'écriture de MPU_RNR / SAU_RNR par le débogueur est ignorée (seule la région choisie par le
  firmware, ou son groupe par les alias en ARMv8-M) ; QEMU 11.1 l'applique (toutes les régions) :
  `tests/test_mpu.py` et `tests/test_trustzone.py` acceptent les deux (`_rnr_ignored`). `mps3-an547` : Cortex-M55 en sécurisé, ITCM 0x10000000, DTCM 0x30000000. Démos : `Reset_Handler` remet la `.bss` à zéro,
  une variable de commande (`fault_kind`, `semihosting_on`) s'écrit après l'arrivée dans `main`.
- QEMU n'émule pas les caches (CLIDR lu à 0 sur mps2-an500 et mps3-an547) : la géométrie, les
  lignes et les séquences de maintenance sont éprouvées sur des registres simulés
  (`tests/test_caches.py`), le reste sur carte.
- QEMU `microbit` (11.1) : le timer du nRF51 s'emballe (sa valeur double d'un coup, jusqu'à 16 s) ;
  les horodatages du journal de la démo RIOT sautent d'autant, newlib comme picolibc. Rien de tel
  sur la F072 (20 s suivies à 0,1 s près). Les tests comparent la durée à l'anneau, pas au temps réel.
- QEMU RISC-V (`virt`, 8.2) : un chargement mal aligné est émulé (pas de faute : la démo
  prend une AMO, rapportée en cause 4) ; `mtvec` ignore une adresse non alignée sur 4 octets
  (bits de mode réservés : gestionnaire `aligned(4)`) ; une lecture sans mémoire (0x80000) est
  une faute d'accès, 0x1000 est la ROM de reset. Pas de trace matérielle, ni PMP décodée, ni
  plusieurs harts (`--core` refusé), ni retour arrière (Unicorn en Thumb seulement).
- RP2350 (`configs/rp2350-zero.cfg`, sonde CMSIS-DAP debugprobe) : OpenOCD de Raspberry Pi
  seulement ; une session par cœur (`USE_SMP 0`, `--core cpu1=127.0.0.1:3334`). « reset run »
  d'OpenOCD relâche les cœurs l'un après l'autre : le cœur 1, lancé par le cœur 0, est renvoyé
  dans la ROM de démarrage ; toujours « reset halt » puis reprise. `--openocd-bin` (clé
  `serveur.openocd-bin`) : l'exécutable, `.cache/openocd-rp` dans la configuration. ETM-M33 :
  ETMv4.2, MAXSPEC 0, COMMOPT 1 (`opencsd.ETM_M33_IDR`). Port de trace par la sonde : alignement de
  la sonde jusqu'à TRACECLK ~21 MHz (calcul) ; fils volants : SWD perturbé dès 36 MHz, démo à 30 MHz
  (1, 2 et 4 bits = OpenCSD ; 4 bits : ~1 session sur 2 en échec, écritures SWD perdues quand
  TRACEDATA2-3 battent, ni SWD à 2 MHz ni cible à 24 MHz n'y font rien : câblage, `--etm-width 2` ;
  mesuré de nouveau plus tard, mêmes fils : 1 bit aussi ~1 sur 2, même taux au code d'avant).
- QEMU et TrustZone (`mps2-an505`) : DSCSR lu à 0 ; accès du débogueur dans le monde courant
  (depuis le non sécurisé : mémoire sécurisée refusée, SAU et SHCSR lus à 0) ; il faut
  NSCCFG.CODENSC (0x50080014) en plus du SAU pour une zone NSC. Plusieurs CPU : un processus
  par cluster (`attach 2`), pas de mode non-stop (OpenOCD non plus).
- Le gdbstub de QEMU 8.2 ignore les écritures du débogueur dans les périphériques (RAM/ROM
  seulement ; QEMU 11.1 les applique) ; QEMU n'émule ni ITM ni SWO.
- QEMU (8.2) sous charge : environ un pas à pas sur quelques centaines revient sans avoir
  exécuté l'instruction (`vCont;s` → mêmes registres). En enjambant un breakpoint, gdb le
  revoit alors au même endroit : un passage compté deux fois (hits, `count=`, messages
  d'action). Masquer les interruptions n'y change rien (`qqemu.sstep` vaut déjà 0x7). Les
  tests qui comptent des passages exacts sous QEMU le tolèrent (`collapse`,
  `tests/test_breakactions.py`).
- Validé sur Nucleo-F746ZG (`tests/test_board_f746.py`) : capture SWO et ITM, ETMv4 par SWO,
  trace de données du DWT, profil par SWO, vue RTOS, temps des tâches. Validé sur
  Nucleo-N657X0-Q (`tests/test_board_n6.py`) : ST-LINK_gdbserver et son relais (mémoire en
  direct, reset), ITM par le SWO de la sonde, ETMv4.5 par l'ETR (boucles LE comprises), DWT
  de l'ARMv8-M. Validé sur Nucleo-F072RB (`tests/test_board_m0.py -k f072`, DEV_ID 0x448,
  `STM32F0x2.svd`) : run-control, `DWT_PCSR` du Cortex-M0, RTOS en marche. Prêt, pas encore
  passé : Nucleo-G070RB (`-k g070`, DEV_ID 0x460, `STM32G070.svd` à confirmer). Jalon 23 :
  TrustZone validée sous QEMU (an505) et sur la N6 (`examples/tz-n6`, `test_board_trustzone.py`),
  plusieurs cœurs sous QEMU (an521) et sur la RP2350-Zero (`tests/test_board_rp2350.py` : CTI,
  trace des deux cœurs par la FIFO de capture, cœur 0 = OpenCSD ; vues du GUI, fautes et semihosting
  d'OpenOCD). Validé sur Nucleo-F446RE (`tests/test_board_f446.py`) :
  ETMv3 par SWO (décodage = OpenCSD sur une vraie capture), filtres plage et start/stop,
  ETMFFLR. Un ETMv3 par SWO sans filtre prend toute la broche : l'ITM n'y passe plus et un
  firmware qui attend sa FIFO se fige (dit par `EtmConfig.summary()`). Validés sur carte
  (jalons 18-22) : chrono (`boards.chrono_passes`, comparé au compte des ticks : SysTick sur la
  F072, `DWT_CYCCNT` sur F746, F446 et N6), journal des tâches en RAM lu en marche (F072), RTT
  en marche (F072, F746, F446, N6), compteurs du DWT (F746, F446) et de la PMU (N6), tables ROM
  (F746, F446, N6, F072) et MPU (F746, F446, N6 ; la STM32F746 n'intègre pas le CTI du Cortex-M7 :
  entrée de la table non présente), état sécurisé du M55 de la N6 (jalon 23, vue Registres), chargeur
  externe de la flash XSPI de la N6 (`MX25UM51245G_STM32N6570-NUCLEO.stldr`), FLM du pack
  Keil.STM32F4xx_DFP sur la F446 (`boards.system_passes`, `flash_by_algorithm`), trace sur
  disque (`boards.record_on_board`, `replay_checks` : F746 et F446 en SWO, N6 en ETR).
  Matrice jalon × carte : `Documentations/Jalons.md`. Un
  firmware recompilé déplace `worker_step` : `etm-stop` de `nucleo-f446re.yaml` est son
  `bx lr` (vérifié par le test) ; `worker_step` y est aligné sur 128 octets pour tenir dans un
  seul bloc du filtre DWT. Validés aussi : démos RIOT, ThreadX et Zephyr et `--rtos` sur la F446
  (`tests/test_board_rtos.py`), trace par tâche sur la F746 (ETMv4 par SWO, cœur ramené à 4 MHz)
  et la N6 (ETR, cycle-accurate) (`test_trace_split_by_task`), RIOT sur la F072
  (`-k riot-f072`), fautes réelles sur la F746, la F446, la F072 et la N6, semihosting d'OpenOCD
  sur la F746, la F446 et la F072 (`tests/test_board_faults.py` ; écriture tamponnée sur le M7 : PC empilé déjà
  dans une appelante). Non validé sur sonde
  réelle : port de trace parallèle, MTB (dont le sens de
  l'adresse source d'une entrée d'exception : prise comme adresse de retour). ETMv4 : M7 (ETMv4.0, par SWO) et M55 (ETMv4.5, par l'ETR d'un
  STM32N6), cycle-accurate et horodatage compris ; BF* suivies comme le dit TRCIDR0.BF (0 sur
  la N6, validé ; 1 : aucune carte).
- ST-LINK_gdbserver : SWV servi en octets ITM bruts (`-z`, débit = `-a` / `-b`) ; l'ST-LINK
  intégré d'une N6 perd parfois un octet de SWO à 2 Mbit/s. Connecter de la vue ITM : le port
  `-z` du serveur (`ItmView._probe_swo`), pas 3443 ; pas de semihosting (RTT à la place).
- OpenCSD et un flux ETMv3 coupé au milieu d'un paquet (arrêt de la cible) : il répète en fin une
  instruction déjà émise. Ne lui donner que les paquets entiers (`Etm3Decoder.buf` : le reste).
- ETMv4 : un atome = un point de passage (`Instr.waypoint` : branchement ou ISB), pas une
  instruction ; en profondeur de spéculation 1, le dernier élément n'est validé qu'au
  suivant ou par `EtmTrace.flush()` (fait à l'arrêt de la cible). OpenCSD 1.4.1 déborde sur
  une vraie trace d'ETM-M7 (Trace Info SPEC=1) : pour le comparer, ramener SPEC à 0.
- OpenOCD 0.12 et un Cortex-M0 (constaté sur STM32F072) : sous reset (`connect_assert_srst`),
  le cœur ne s'arrête pas sur un simple halt et gdb est refusé → `gdb-attach { reset halt }`
  dans les `.cfg` des M0/M0+ ; un arrêt de watchpoint arrive en SIGTRAP sans adresse →
  `Session._watch_trap` (DFSR.DWTTRAP, valeur, condition) ; l'interruption d'un `halt()`
  doublée par un breakpoint est appliquée après la reprise suivante → absorbée
  (`_stale_interrupt`). Lectures en marche à ~2 ms : aucun parcours des listes FreeRTOS n'est
  cohérent → état de chaque tâche lu dans son TCB (`freertos._collect_tcbs`). La tâche
  courante peut n'être dans aucune liste (SysTick qui interrompt `vTaskDelay` entre
  `uxListRemove` et `vListInsert`, ordonnanceur suspendu) : gardée par `pxCurrentTCB`,
  son élément d'état vérifié (`pvOwner`), dans les deux collectes.
- STM32F446 à 180 MHz (constaté avec la démo RIOT) : cœur exécutant depuis la flash, une lecture
  de la flash par la sonde rend souvent la ligne de 16 octets précédente ; rien de faux cœur
  arrêté, ni s'il tourne en RAM. Un nom de tâche en flash se prend donc dans l'ELF
  (`SymbolTable.const_cstr`, `rtos.model.name_at`), jamais gardé d'une lecture en marche.
- Zephyr sur STM32 : sans `CONFIG_STM32_ENABLE_DEBUG_SLEEP_STOP`, il coupe au démarrage le
  débogage en sommeil (DBGMCU_CR) ; plus aucune lecture en marche dès que le cœur dort.
- OpenOCD 0.12 recopie dans son journal (stderr, et console gdb cible en marche) le
  résultat de chaque commande TCL : passer par `OpenOcdTcl.query()`, jamais `command()`,
  pour tout ce qui renvoie des données. Le stderr des serveurs doit rester drainé
  (`TargetServer._drain`) : un tube plein bloque OpenOCD entier.
- Tests GUI : fermer chaque `App` avec `close_app()`. Les tests font tourner Tk par
  `update()`, jamais `mainloop()` : un appel Tcl depuis un autre fil y attend une seconde
  puis échoue (« main thread is not in main loop »). Le ramasse-miettes se déclenchant dans
  n'importe quel fil (conversion QEMU, décodage SWO, lecture d'un SVD), `tests/conftest.py`
  rend muets hors du thread principal les `__del__` de `Variable`, `Image` et `Font` (et des
  `PhotoImage` de Pillow : images des thèmes de ttkbootstrap), et
  ramasse les objets à la fin de chaque test (`_collect_tk_garbage`) et de chaque session
  GUI sur carte (`boards.run_gui`). Un rappel de `trace_add` est une commande Tcl qui retient
  la vue (cycle invisible du ramasse-miettes) : `View.destroy` retire les traces de ses
  variables. Une App ainsi libérée peut être ramassée dans un fil de travail qui la tenait
  encore à sa fermeture : son interpréteur Tcl y serait détruit hors de son thread (« Tcl_AsyncDelete:
  async handler deleted by the wrong thread », arrêt net du processus) ; `tests/conftest.py` garde
  l'interpréteur de chaque `Tk` jusqu'à la sortie (`_TCL_INTERPRETERS`).
