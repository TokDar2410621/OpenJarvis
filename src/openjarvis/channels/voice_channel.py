"""VoiceChannel : la voix temps reel de Dan comme canal OpenJarvis.

Patch local (Darius, 2026-07-29), conforme a la voie d'insertion canonique de
l'issue upstream #250 : la voix est un Channel comme les autres, pas un mode
noyau. Architecture retenue apres recherche (pattern Chat-Supervisor) :

  - Le SIDECAR (bin/dan-live.py) tient la session Gemini Live dans un process
    SEPARE : s'il crashe ou gele, le serveur ne bouge pas. C'est la reponse a
    l'incident de juin (connecteur OAuth qui gelait toute la boucle).
  - Le sidecar n'a AUCUN outil metier : un seul outil ask_dan qui rappelle
    l'orchestrator par HTTP. Un seul cerveau, jamais deux.
  - Ce channel SUPERVISE le sidecar (connect = spawn, disconnect = kill,
    status = poll) et lui POUSSE du texte a dire via un mini port de controle
    TCP local (send = Dan le dit a voix haute). C'est ce qui permet aux alertes
    proactives et aux fins de taches d'etre PARLEES.

Le flux entrant (ce que Darius dit) ne passe PAS par on_message : il arrive a
l'orchestrator par le POST /v1/chat/completions du sidecar. On garde ce trajet
la : il fonctionne, il est trace, et il ne depend pas du bridge de channels.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelMessage,
    ChannelStatus,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)

# Port de controle du sidecar (protocole : une ligne UTF-8 = un texte a dire).
CTRL_PORT = int(os.environ.get("DAN_LIVE_CTRL_PORT", "8765"))
SIDECAR = os.environ.get(
    "DAN_LIVE_SCRIPT",
    r"C:\Users\Darius\AppData\Local\OpenJarvis\bin\dan-live.py",
)


@ChannelRegistry.register("voice")
class VoiceChannel(BaseChannel):
    """Superviseur du sidecar voix (Gemini Live)."""

    channel_id = "voice"

    def __init__(self, *, bus: Optional[EventBus] = None, **_: Any) -> None:
        self._bus = bus
        self._handlers: List[ChannelHandler] = []
        self._proc: Optional[subprocess.Popen] = None
        # Chien de garde (2026-08-02) : la voix mourait en silence (kills
        # externes, nettoyages de process, GoAway rates) et restait morte
        # jusqu'a ce qu'on s'en apercoive. Desormais : tant que Darius a dit
        # ON (_want_on) et pas STOP, toute mort est suivie d'un respawn.
        self._want_on = False
        self._watchdog_started = False
        # Serialise connect/disconnect. Sans ce verrou, un POST /v1/voice/start
        # arrivant pendant que le watchdog relance produisait DEUX sidecars :
        # les deux passaient _alive() a False avant qu'aucun n'ait demarre.
        # Constate le 2026-08-05 : quatre process dan-live en parallele, donc
        # quatre micros ouverts et quatre sessions Gemini qui se repondent.
        self._lock = threading.RLock()

    # -- cycle de vie -------------------------------------------------------

    def connect(self) -> None:
        """Demarre le sidecar s'il ne tourne pas deja, et arme le watchdog."""
        with self._lock:
            self._connect_locked()

    def _connect_locked(self) -> None:
        self._want_on = True
        self._start_watchdog()
        if self._alive():
            return
        if self._ctrl_ping():
            # Un dan-live lance a la main occupe deja le port de controle :
            # on ne double pas le micro, on s'y rattache en esprit (status
            # le verra CONNECTED via le ping).
            logger.info("VoiceChannel: sidecar deja actif hors supervision")
            return
        env = {**os.environ, "DAN_LIVE_CTRL_PORT": str(CTRL_PORT)}
        env.update(self._audio_env())
        # Journal permanent (2026-08-02) : la voix mourait en silence a
        # repetition et DEVNULL rendait chaque mort indiagnosticable. Toute la
        # sortie du sidecar va desormais dans ~/.openjarvis/voice-sidecar.log
        # (tronque a 512 Ko au demarrage pour ne pas enfler sans fin).
        log_path = os.path.expanduser("~/.openjarvis/voice-sidecar.log")
        try:
            if os.path.exists(log_path) and os.path.getsize(log_path) > 512_000:
                os.remove(log_path)
            log_fh = open(log_path, "a", encoding="utf-8", errors="replace")
            log_fh.write(f"\n===== lancement {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
            log_fh.flush()
        except Exception:
            log_fh = subprocess.DEVNULL
        # sys.executable = le python du venv du serveur : le meme que celui
        # qui a valide le prototype.
        self._proc = subprocess.Popen(
            [sys.executable, SIDECAR],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT if log_fh is not subprocess.DEVNULL else subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        logger.info("VoiceChannel: sidecar lance (pid %s)", self._proc.pid)

    def disconnect(self) -> None:
        """Arrete le sidecar, ARBRE COMPLET, plus tout orphelin restant.

        Corrige le 2026-08-05. Deux fuites cumulaient des sidecars fantomes :

        1. Le python du venv relance un python systeme sur le meme script :
           terminate() sur le parent laissait le PETIT-FILS vivant, micro
           ouvert et session Gemini active. Chaque cycle arret/demarrage en
           abandonnait un. taskkill /T tue l'arbre.
        2. Un sidecar lance hors supervision (a la main, ou survivant d'un
           redemarrage du serveur) n'etait jamais dans self._proc, donc jamais
           tue. Le balayage final s'en charge par ligne de commande.

        Symptome vecu : quatre process dan-live simultanes, quatre micros,
        quatre voix qui se repondent. Impossible d'avoir une conversation.
        """
        with self._lock:
            self._want_on = False  # STOP explicite : pas de resurrection
            proc, self._proc = self._proc, None
            if proc is not None and proc.poll() is None:
                self._kill_tree(proc.pid)
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            self._sweep_strays()
            logger.info("VoiceChannel: sidecar arrete")

    @staticmethod
    def _audio_env() -> dict:
        """Route la voix vers les ecouteurs quand il y en a, sinon le PC.

        Pose le 2026-08-05 : DAN_LIVE_OUTPUT etait fige sur « Senary » au
        niveau utilisateur depuis que Dan parlait a la Roku TV. Darius a
        connecte ses ecouteurs Bluetooth et n'entendait toujours rien : Dan
        parlait dans les enceintes du PC, dans une piece vide.

        Trois choix a chaque demarrage, delegues a dan_audio.py :
          - sortie sur les ecouteurs s'ils sont la, jamais la television
          - entree TOUJOURS le micro du PC, jamais celui des ecouteurs
            (sinon Windows bascule en mains-libres et degrade la voix)
          - coupure de parole activee seulement avec des ecouteurs, ou
            l'absence d'echo la rend possible
        """
        env: dict = {}
        try:
            import importlib.util

            chemin = os.path.join(os.path.dirname(SIDECAR), "dan_audio.py")
            if not os.path.exists(chemin):
                return env
            spec = importlib.util.spec_from_file_location("dan_audio", chemin)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sortie, entree, casque = mod.choisir()
            # TOUJOURS pose, meme vide : la variable existe au niveau
            # utilisateur avec la valeur « Senary » et survivrait sinon. Vide
            # signifie « suis la sortie par defaut de Windows », ce que fait
            # toute autre application. Darius branche un Bluetooth, Windows
            # bascule, Dan suit, sans rien a reconfigurer.
            env["DAN_LIVE_OUTPUT"] = sortie or ""
            if entree:
                env["DAN_LIVE_INPUT"] = entree
            env["DAN_LIVE_BARGE_IN"] = "1" if casque else "0"
            logger.info(
                "VoiceChannel: audio -> sortie %s, entree %r, coupure %s",
                sortie or "(defaut Windows)", entree, "oui" if casque else "non",
            )
        except Exception as exc:
            logger.warning("VoiceChannel: choix audio impossible (%s)", exc)
        return env

    @staticmethod
    def _kill_tree(pid: int) -> None:
        """Tue le process ET sa descendance. /T est le point essentiel."""
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass

    @staticmethod
    def _sweep_strays() -> None:
        """Elimine tout process dan-live encore vivant, supervise ou non."""
        script = os.path.basename(SIDECAR)
        try:
            out = subprocess.run(
                ["wmic", "process", "where",
                 "name like '%python%'", "get", "ProcessId,CommandLine", "/format:csv"],
                capture_output=True, text=True, timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
        except Exception:
            return
        for ligne in out.splitlines():
            if script not in ligne:
                continue
            pid = ligne.rstrip(",").rsplit(",", 1)[-1].strip()
            if pid.isdigit():
                VoiceChannel._kill_tree(int(pid))
                logger.warning("VoiceChannel: orphelin dan-live tue (pid %s)", pid)

    # -- envoi (le serveur fait PARLER Dan) --------------------------------

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: Dict[str, Any] | None = None,
    ) -> bool:
        """Pousse un texte au sidecar : Dan le dit a voix haute."""
        text = (content or "").replace("\n", " ").strip()
        if not text:
            return False
        try:
            with socket.create_connection(("127.0.0.1", CTRL_PORT), timeout=3) as s:
                s.sendall((text + "\n").encode("utf-8"))
                s.settimeout(5)
                ack = s.recv(8)
            ok = ack.startswith(b"OK")
        except OSError:
            ok = False
        if ok and self._bus is not None:
            self._bus.publish(
                EventType.CHANNEL_MESSAGE_SENT,
                {"channel": "voice", "content": text, "conversation_id": conversation_id},
            )
        return ok

    # -- etat ---------------------------------------------------------------

    def status(self) -> ChannelStatus:
        if self._alive():
            # Process vivant ; CONNECTING tant que le port de controle ne
            # repond pas (session Gemini encore en train de s'etablir).
            return (
                ChannelStatus.CONNECTED
                if self._ctrl_ping()
                else ChannelStatus.CONNECTING
            )
        if self._ctrl_ping():
            return ChannelStatus.CONNECTED  # sidecar lance a la main
        return ChannelStatus.DISCONNECTED

    def state_detail(self) -> Dict[str, Any]:
        """Etat fin du sidecar pour l'orbe du HUD : parle / reflechit / ecoute.

        Interroge le port de controle (commande STATE). Renvoie un dict vide
        si le sidecar ne repond pas : l'appelant retombe sur le statut gros
        grain, jamais d'erreur pour un detail cosmetique.
        """
        try:
            with socket.create_connection(("127.0.0.1", CTRL_PORT), timeout=1) as s:
                s.sendall(b"STATE\n")
                s.settimeout(2)
                raw = s.recv(256).decode("utf-8", errors="replace").strip()
            import json as _json

            data = _json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def list_channels(self) -> List[str]:
        return ["voice"]

    def on_message(self, handler: ChannelHandler) -> None:
        # Flux entrant deja route par le sidecar (ask_dan -> HTTP). Garde
        # tout de meme le handler : un futur pont pourrait s'en servir.
        self._handlers.append(handler)

    # -- interne ------------------------------------------------------------

    def _start_watchdog(self) -> None:
        if self._watchdog_started:
            return
        self._watchdog_started = True
        import threading

        def _watch() -> None:
            import time as _t

            while True:
                _t.sleep(20)
                if not self._want_on:
                    continue
                if self._alive() or self._ctrl_ping():
                    continue
                logger.warning("VoiceChannel: sidecar mort, resurrection")
                try:
                    # connect() re-arme tout ; _want_on est deja True.
                    self._proc = None
                    self.connect()
                except Exception:
                    logger.exception("VoiceChannel: echec de la resurrection")

        threading.Thread(target=_watch, daemon=True, name="voice-watchdog").start()

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @staticmethod
    def _ctrl_ping() -> bool:
        """Le port de controle repond-il ? PING attend PONG."""
        try:
            with socket.create_connection(("127.0.0.1", CTRL_PORT), timeout=1) as s:
                s.sendall(b"PING\n")
                s.settimeout(2)
                return s.recv(8).startswith(b"PONG")
        except OSError:
            return False


__all__ = ["VoiceChannel"]
