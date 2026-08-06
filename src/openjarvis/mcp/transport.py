"""MCP transport implementations."""

from __future__ import annotations

import os
import queue
import subprocess
import threading
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, List, Optional

from openjarvis.mcp.protocol import MCPRequest, MCPResponse

if TYPE_CHECKING:
    from openjarvis.mcp.server import MCPServer


class MCPTransport(ABC):
    """Abstract transport layer for MCP communication."""

    @abstractmethod
    def send(self, request: MCPRequest) -> MCPResponse:
        """Send a request and return the response."""

    def send_notification(self, request: MCPRequest) -> None:
        """Send a JSON-RPC notification (no response expected).

        The default implementation delegates to :meth:`send` and discards the
        response.  Transports may override this when the server returns no
        body for notifications (e.g. HTTP 202 Accepted).
        """
        self.send(request)

    @abstractmethod
    def close(self) -> None:
        """Release transport resources."""


class InProcessTransport(MCPTransport):
    """Direct in-process transport for testing.

    Routes requests directly to an ``MCPServer`` instance without
    serialization overhead.
    """

    def __init__(self, server: MCPServer) -> None:
        self._server = server

    def send(self, request: MCPRequest) -> MCPResponse:
        """Dispatch request directly to the server."""
        return self._server.handle(request)

    def close(self) -> None:
        """No resources to release."""


class StdioTransport(MCPTransport):
    """JSON-RPC over stdin/stdout subprocess transport.

    Launches a subprocess and communicates via JSON lines on
    stdin/stdout.
    """

    def __init__(self, command: List[str]) -> None:
        self._command = command
        self._process: Optional[subprocess.Popen[str]] = None
        self._start()

    def _start(self) -> None:
        """Start the subprocess."""
        self._process = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            # Le transport stdio MCP est de l'UTF-8 par specification. Sans
            # `encoding`, text=True decode avec la page de code locale : cp1252
            # sous Windows, ou le tiret long UTF-8 (E2 80 94) devient "aEUR"" et
            # chaque accent d'une note du cerveau ressort abime. Vecu le
            # 2026-08-05 : read-note rendait "Plan de financement aEUR" Darius".
            # `errors="replace"` evite qu'un octet isole tue tout le transport.
            encoding="utf-8",
            errors="replace",
        )

    def _kill_tree(self) -> None:
        """Tue le sous-processus ET toute sa descendance."""
        proc = self._process
        if proc is None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True, timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def send(self, request: MCPRequest) -> MCPResponse:
        """Write request as JSON line, read response line."""
        proc = self._process
        if proc is not None and proc.poll() is not None:
            # Le serveur est mort depuis le dernier appel : on le relance au
            # lieu de rendre l'outil indisponible jusqu'au prochain
            # redemarrage de Dan. Un seul depassement de delai condamnait
            # l'outil pour la journee (mesure 2026-08-05 : page-agent mort a
            # 45 s puis « Transport process is not running » en 0,0 s pour
            # tous les appels suivants, sans qu'aucun message ne le dise).
            self._process = None
            proc = None
        if proc is None:
            try:
                self._start()
                proc = self._process
            except Exception as exc:
                raise RuntimeError(f"Transport process is not running: {exc}") from exc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("Transport process is not running")

        line = request.to_json() + "\n"
        proc.stdin.write(line)
        proc.stdin.flush()

        # Lecture AVEC timeout. proc.stdout.readline() est bloquant sans limite :
        # si le serveur MCP se bloque (ex. mcp-remote qui attend une re-auth OAuth
        # impossible en arriere-plan), tout le serveur Dan gele. On lit donc dans
        # un thread et on abandonne apres un delai -> erreur propre au lieu d'un gel.
        timeout = float(os.environ.get("OPENJARVIS_MCP_TIMEOUT", "45"))
        result_q: "queue.Queue[str]" = queue.Queue(maxsize=1)

        def _reader() -> None:
            try:
                result_q.put(proc.stdout.readline())  # type: ignore[union-attr]
            except Exception:
                try:
                    result_q.put("")
                except Exception:
                    pass

        threading.Thread(target=_reader, daemon=True).start()
        try:
            response_line = result_q.get(timeout=timeout)
        except queue.Empty:
            # Le serveur MCP ne repond pas a temps. On tue le sous-processus
            # bloque pour ne pas desynchroniser les appels suivants.
            #
            # ARBRE ENTIER, pas seulement le premier maillon (2026-08-05). La
            # commande reelle est souvent « cmd /c wrapper.cmd » qui lance npx
            # qui lance node : quatre niveaux, et .kill() n'en tuait qu'un. Le
            # node survivant gardait son port, donc tout redemarrage echouait
            # ensuite sur EADDRINUSE. Vecu avec page-agent : un orphelin a tenu
            # le port 38401 pendant sept heures et l'outil a disparu de la
            # liste de Dan, qui repondait a juste titre « je ne peux pas
            # cliquer ». Darius l'a pris pour un refus.
            self._kill_tree()
            self._process = None
            raise RuntimeError(
                f"MCP timeout ({timeout:.0f}s) : serveur MCP bloque "
                "(token expire / re-auth requise ?)"
            )
        if not response_line:
            raise RuntimeError("No response from subprocess")
        return MCPResponse.from_json(response_line.strip())

    def send_notification(self, request: MCPRequest) -> None:
        """Send a JSON-RPC notification — write only, never read.

        Overrides the base implementation: stdio servers do not reply
        to notifications, so the default ``send()`` would block forever
        on ``proc.stdout.readline()``.
        """
        proc = self._process
        if proc is None or proc.stdin is None:
            raise RuntimeError("Transport process is not running")
        line = request.to_json() + "\n"
        proc.stdin.write(line)
        proc.stdin.flush()

    def close(self) -> None:
        """Terminate the subprocess ET sa descendance.

        terminate() seul ne tuait que « cmd /c wrapper.cmd » et laissait le
        node lance par npx vivant avec son port : c'est ainsi que naissaient
        les orphelins qui bloquaient tous les demarrages suivants.
        """
        if self._process is not None:
            self._kill_tree()
            try:
                self._process.wait(timeout=5)
            except Exception:
                pass
            self._process = None


class StreamableHTTPTransport(MCPTransport):
    """MCP Streamable HTTP transport (JSON-RPC over HTTP).

    Uses a persistent ``httpx.Client`` session, tracks the
    ``Mcp-Session-Id`` header, and sends the ``Accept`` header
    required by the MCP Streamable HTTP specification.
    """

    def __init__(
        self,
        url: str,
        *,
        token: Optional[str] = None,
        connect_timeout: float = 10.0,
        request_timeout: float = 60.0,
    ) -> None:
        import httpx

        self._url = url
        self._token = token
        self._session_id: Optional[str] = None
        self._client = httpx.Client(
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=request_timeout,
                write=request_timeout,
                pool=connect_timeout,
            ),
        )

    def _safe_url(self) -> str:
        """Return scheme://host:port without path or query (avoids leaking tokens)."""
        from urllib.parse import urlparse

        parsed = urlparse(self._url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _build_headers(self) -> dict:
        """Build common request headers.

        Sends ``Authorization: Bearer <token>`` when the transport was
        constructed with a token (#461) — required by authenticated MCP
        servers such as Home Assistant's. Falsy tokens (None / empty
        string) deliberately do NOT send the header, matching the
        upstream MCP spec and the cfg.get("token") plumbing in the
        builder.
        """
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._session_id is not None:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _post(self, request: MCPRequest) -> Any:
        """Post a request and return the raw httpx response."""
        import httpx

        headers = self._build_headers()
        try:
            response = self._client.post(
                self._url,
                json=request.to_dict(),
                headers=headers,
            )
            response.raise_for_status()
        except httpx.ConnectError as exc:
            raise RuntimeError(
                f"Failed to connect to MCP server at {self._safe_url()}: {exc}"
            ) from exc
        except httpx.TimeoutException as exc:
            raise RuntimeError(
                f"Timeout communicating with MCP server at {self._safe_url()}: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"MCP server at {self._safe_url()} returned HTTP "
                f"{exc.response.status_code}"
            ) from exc

        # Track session id from the first response
        new_session_id = response.headers.get("mcp-session-id")
        if new_session_id is not None:
            self._session_id = new_session_id
        return response

    @staticmethod
    def _extract_json_from_sse(text: str) -> str:
        """Extract JSON payload from an SSE response body.

        MCP Streamable HTTP servers may respond with ``text/event-stream``
        instead of ``application/json``.  In that case the body looks like::

            event: message
            data: {"jsonrpc":"2.0", ...}

        This helper finds the last ``data:`` line and returns its content,
        which is the actual JSON-RPC response.
        """
        last_data = ""
        for line in text.splitlines():
            if line.startswith("data:"):
                last_data = line[len("data:") :].strip()
        if not last_data:
            raise RuntimeError(
                "SSE response contained no 'data:' lines"
                " — cannot extract JSON-RPC payload"
            )
        return last_data

    def send(self, request: MCPRequest) -> MCPResponse:
        """Send request via HTTP POST following the MCP Streamable HTTP spec.

        Handles both ``application/json`` and ``text/event-stream`` responses
        as allowed by the MCP Streamable HTTP specification.
        """
        response = self._post(request)
        content_type = response.headers.get("content-type", "")
        body = response.text
        if "text/event-stream" in content_type or body.lstrip().startswith("event:"):
            body = self._extract_json_from_sse(body)
        return MCPResponse.from_json(body)

    def send_notification(self, request: MCPRequest) -> None:
        """Send a notification — accept any 2xx, don't parse the body."""
        # Track session id but don't try to parse a JSON-RPC response.
        # Servers may return 202 Accepted with an empty body.
        self._post(request)

    def close(self) -> None:
        """Close the underlying httpx client."""
        self._client.close()


# Backward-compatible alias
SSETransport = StreamableHTTPTransport


__all__ = [
    "InProcessTransport",
    "MCPTransport",
    "SSETransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
