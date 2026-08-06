"""Route handlers for the OpenAI-compatible API server."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from openjarvis.core.types import Message, Role
from openjarvis.server.models import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatMessage,
    ChatCompletionResponse,
    Choice,
    ChoiceMessage,
    ComplexityInfo,
    DeltaMessage,
    ModelListResponse,
    ModelObject,
    StreamChoice,
    UsageInfo,
)

router = APIRouter()


def _to_messages(chat_messages) -> list[Message]:
    """Convert Pydantic ChatMessage objects to core Message objects."""
    messages = []
    for m in chat_messages:
        role = Role(m.role) if m.role in {r.value for r in Role} else Role.USER
        messages.append(
            Message(
                role=role,
                content=m.content or "",
                name=m.name,
                tool_call_id=m.tool_call_id,
            )
        )
    return messages


@router.post("/v1/chat/completions")
async def chat_completions(request_body: ChatCompletionRequest, request: Request):
    """Handle chat completion requests (streaming and non-streaming)."""
    engine = request.app.state.engine
    agent = getattr(request.app.state, "agent", None)
    model = request_body.model

    # Inject memory context into messages before dispatching
    config = getattr(request.app.state, "config", None)
    memory_backend = getattr(request.app.state, "memory_backend", None)
    if (
        config is not None
        and memory_backend is not None
        and config.agent.context_from_memory
        and request_body.messages
    ):
        try:
            from openjarvis.tools.storage.context import ContextConfig, inject_context

            # Extract query from the last user message
            query_text = ""
            for m in reversed(request_body.messages):
                if m.role == "user" and m.content:
                    query_text = m.content
                    break

            if query_text:
                messages = _to_messages(request_body.messages)
                ctx_cfg = ContextConfig(
                    top_k=config.memory.context_top_k,
                    min_score=config.memory.context_min_score,
                    max_context_tokens=config.memory.context_max_tokens,
                )
                enriched = inject_context(
                    query_text,
                    messages,
                    memory_backend,
                    config=ctx_cfg,
                )
                # Rebuild request messages from enriched Message objects
                if len(enriched) > len(messages):
                    from openjarvis.server.models import ChatMessage

                    new_msgs = []
                    for msg in enriched:
                        new_msgs.append(
                            ChatMessage(
                                role=msg.role.value,
                                content=msg.content,
                                name=msg.name,
                                tool_call_id=getattr(msg, "tool_call_id", None),
                            )
                        )
                    request_body.messages = new_msgs
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Memory context injection failed",
                exc_info=True,
            )

    # Run complexity analysis on the last user message
    complexity_info = None
    query_text_for_complexity = ""
    for m in reversed(request_body.messages):
        if m.role == "user" and m.content:
            query_text_for_complexity = m.content
            break
    if query_text_for_complexity:
        try:
            from openjarvis.learning.routing.complexity import (
                adjust_tokens_for_model,
                score_complexity,
            )

            cr = score_complexity(query_text_for_complexity)
            suggested = adjust_tokens_for_model(
                cr.suggested_max_tokens,
                model,
            )
            complexity_info = ComplexityInfo(
                score=cr.score,
                tier=cr.tier,
                suggested_max_tokens=suggested,
            )
            # Bump max_tokens when complexity suggests more than what
            # the client requested — never reduce below the request value.
            if suggested > request_body.max_tokens:
                request_body.max_tokens = suggested
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Complexity analysis failed",
                exc_info=True,
            )

    if request_body.stream:
        # When the client passes `tools`, stream the model's raw
        # OpenAI-compat function-calling decision directly from the engine
        # (bypassing the agent) — the streaming mirror of the non-streaming
        # #454 fix.  Routing tools through the agent stream bridge ignored
        # `request_body.tools`, ran the agent's own tool loop, and
        # word-split generic filler content into fake token deltas, so the
        # caller's tool_calls were dropped entirely (the streaming analog of
        # #414).  For plain chat (no tools), stream token-by-token directly
        # from the engine for true real-time output.
        if request_body.tools:
            return await _handle_stream_tools(
                engine, model, request_body, complexity_info
            )
        # Dan "mode outils" : streaming MAIS via l'orchestrator (Cerveau + outils
        # + traces). L'agent tourne en entier puis le resultat est emis en SSE.
        if request_body.agent_mode and agent is not None:
            return _handle_stream_agent(
                agent,
                model,
                request_body,
                complexity_info,
                trace_store=getattr(request.app.state, "trace_store", None),
                bus=getattr(request.app.state, "bus", None),
            )
        return await _handle_stream(engine, model, request_body, complexity_info)

    # Non-streaming: use agent if available, otherwise direct engine call.
    #
    # EXCEPTION: when the client explicitly passed `tools`, they're asking
    # for raw OpenAI-compat function-calling — return the model's
    # tool_call decision verbatim. Routing through `_handle_agent` would
    # call `agent.run(input_text)`, which IGNORES `request_body.tools`,
    # runs the agent's own internal tool loop with its own (different)
    # tool spec, and returns only `result.content` — so the model's
    # tool_calls vanish and the user sees a generic acknowledgement
    # (e.g. "Understood. If you have another request...") that the
    # agent's re-prompted LLM produced. See #414.
    #
    # If a future caller needs agent orchestration WITH client-supplied
    # tools (e.g. injecting MCP tools through this endpoint and wanting
    # the agent to execute them), add an explicit opt-in header rather
    # than removing this guard — silent re-routing is what produced #414.
    if agent is not None and not request_body.tools:
        return _handle_agent(
            agent,
            model,
            request_body,
            complexity_info,
            trace_store=getattr(request.app.state, "trace_store", None),
            bus=getattr(request.app.state, "bus", None),
        )

    bus = getattr(request.app.state, "bus", None)
    return _handle_direct(
        engine,
        model,
        request_body,
        bus=bus,
        complexity_info=complexity_info,
    )


def _handle_direct(
    engine,
    model: str,
    req: ChatCompletionRequest,
    bus=None,
    complexity_info=None,
) -> ChatCompletionResponse:
    """Direct engine call without agent."""
    messages = _to_messages(req.messages)
    kwargs: dict[str, Any] = {}
    if req.tools:
        kwargs["tools"] = req.tools
    if bus:
        from openjarvis.telemetry.instrumented_engine import InstrumentedEngine
        from openjarvis.telemetry.wrapper import instrumented_generate

        # `app.state.engine` may already be an InstrumentedEngine (the
        # common case when telemetry is wired in). If we then wrap it
        # with `instrumented_generate`, BOTH layers fire a
        # TELEMETRY_RECORD per call:
        #
        #   - InstrumentedEngine.generate() publishes a FULL record
        #     (energy_joules, GPU stats, token_counting_version, ...).
        #   - instrumented_generate() publishes a BARE record (timing +
        #     tokens only; no energy meter, no version stamp).
        #
        # The doubled count was the dominant driver of the bimodal
        # Wh/token distribution on the public leaderboard.
        #
        # The fix below is NOT "unwrap and call instrumented_generate":
        # that would have replaced "doubled records" with "every
        # request emits only a bare record with no energy / no version",
        # which the leaderboard's `current_methodology_only=True` filter
        # would then drop entirely. Instead, when the engine is already
        # an InstrumentedEngine, skip the wrapper and call `generate`
        # directly — InstrumentedEngine publishes the full per-record
        # event itself with energy + version intact. Only fall back to
        # the lightweight wrapper for engines that aren't already
        # instrumented.
        if isinstance(engine, InstrumentedEngine):
            result = engine.generate(
                messages,
                model=model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                **kwargs,
            )
        else:
            result = instrumented_generate(
                engine,
                messages,
                model=model,
                bus=bus,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                **kwargs,
            )
    else:
        result = engine.generate(
            messages,
            model=model,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            **kwargs,
        )
    content = result.get("content", "")
    usage = result.get("usage", {})

    choice_msg = ChoiceMessage(role="assistant", content=content)
    # Include tool calls if present
    tool_calls = result.get("tool_calls")
    if tool_calls:
        choice_msg.tool_calls = [
            {
                "id": tc.get("id", ""),
                "type": "function",
                "function": {
                    "name": tc.get("name", ""),
                    "arguments": tc.get("arguments", "{}"),
                },
            }
            for tc in tool_calls
        ]

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=choice_msg,
                finish_reason=result.get("finish_reason", "stop"),
            )
        ],
        usage=UsageInfo(
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
        ),
        complexity=complexity_info,
    )


def _handle_agent(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    trace_store=None,
    bus=None,
) -> ChatCompletionResponse:
    """Run through agent."""
    from openjarvis.agents._stubs import AgentContext

    # Build context from prior messages
    ctx = AgentContext()
    if len(req.messages) > 1:
        prior = _to_messages(req.messages[:-1])
        for m in prior:
            ctx.conversation.add(m)

    # Last message is the input
    input_text = req.messages[-1].content if req.messages else ""

    # Override agent model for this request if the caller specified one
    original_model = agent._model
    if model:
        agent._model = model
    try:
        if trace_store is not None:
            # Enregistre une trace de l'interaction (necessaire pour la boucle
            # d'apprentissage : jarvis optimize skills lit ces traces).
            from openjarvis.traces.collector import TraceCollector

            # Le trace_store du serveur est deja abonne au bus (app.py) et
            # sauvegarde via l'evenement TRACE_COMPLETE. Si on lui passe AUSSI
            # le store en direct, la trace est sauvee deux fois (UNIQUE failed).
            # Avec bus -> store=None (sauvegarde via l'abonnement, et le collector
            # capte les events tool/inference pour des steps detaillees).
            # Sans bus -> sauvegarde directe (trace minimale).
            if bus is not None:
                collector = TraceCollector(agent, store=None, bus=bus)
            else:
                collector = TraceCollector(agent, store=trace_store, bus=None)
            result = collector.run(input_text, context=ctx)
        else:
            result = agent.run(input_text, context=ctx)
    finally:
        agent._model = original_model

    usage = UsageInfo(
        prompt_tokens=result.metadata.get("prompt_tokens", 0),
        completion_tokens=result.metadata.get("completion_tokens", 0),
        total_tokens=result.metadata.get("total_tokens", 0),
    )

    # Include audio metadata if the agent produced audio (e.g. morning digest)
    audio_meta = None
    audio_path = result.metadata.get("audio_path", "")
    if audio_path:
        from pathlib import Path

        from openjarvis.server.models import AudioMeta

        if Path(audio_path).exists():
            audio_meta = AudioMeta(url="/api/digest/audio")

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=ChoiceMessage(
                    role="assistant",
                    content=result.content,
                    audio=audio_meta,
                ),
                finish_reason="stop",
            )
        ],
        usage=usage,
        complexity=complexity_info,
    )


def _handle_stream_agent(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    trace_store=None,
    bus=None,
):
    """Mode outils en streaming : execute l'orchestrator (Cerveau + outils +
    traces) puis emet le resultat complet au format SSE. Pas de mot-a-mot en
    direct (l'agent termine son raisonnement avant de repondre)."""
    import json as _json

    # Reutilise le chemin non-streaming (qui enregistre la trace).
    response = _handle_agent(
        agent, model, req, complexity_info, trace_store=trace_store, bus=bus
    )
    try:
        content = response.choices[0].message.content or ""
    except Exception:
        content = ""

    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    async def generate():
        # chunk de role
        role_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {role_chunk.model_dump_json()}\n\n"
        # contenu (en un seul chunk : l'agent a deja tout produit)
        content_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(content=content))],
        )
        yield f"data: {content_chunk.model_dump_json()}\n\n"
        # chunk de fin
        finish = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason="stop")],
        )
        finish_dict = _json.loads(finish.model_dump_json())
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = "cloud"
        finish_dict["telemetry"]["agent_mode"] = True
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream_tools(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
):
    """Stream a raw OpenAI-compat function-calling response via SSE.

    Used when the client passes `tools` together with `stream:true`.  Sources
    tool_calls from ``engine.stream_full()`` (which forwards the tools to the
    backend and parses tool_calls out of the streamed response) and emits them
    as SSE deltas, bypassing the agent entirely.  This is the streaming mirror
    of the non-streaming ``_handle_direct`` tool path.

    Engines without a tool-aware ``stream_full`` override fall back to the
    base-class default (content tokens + a ``stop`` finish_reason, no
    tool_calls) — identical to the prior plain-stream behaviour, so this never
    regresses non-tool-capable engines.
    """
    from openjarvis.server.cloud_router import is_cloud_model

    messages = _to_messages(req.messages)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    use_cloud = is_cloud_model(model)

    async def generate():
        # Send the role chunk first (OpenAI convention).
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        finish_reason = "stop"
        try:
            async for sc in engine.stream_full(
                messages,
                model=model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                tools=req.tools,
            ):
                if sc.content:
                    content_chunk = ChatCompletionChunk(
                        id=chunk_id,
                        model=model,
                        choices=[StreamChoice(delta=DeltaMessage(content=sc.content))],
                    )
                    yield f"data: {content_chunk.model_dump_json()}\n\n"
                if sc.tool_calls:
                    tc_chunk = ChatCompletionChunk(
                        id=chunk_id,
                        model=model,
                        choices=[
                            StreamChoice(delta=DeltaMessage(tool_calls=sc.tool_calls))
                        ],
                    )
                    yield f"data: {tc_chunk.model_dump_json()}\n\n"
                if sc.finish_reason:
                    finish_reason = sc.finish_reason
        except Exception as exc:
            import logging

            logging.getLogger("openjarvis.server").error(
                "Tool stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError during generation: {exc}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason=finish_reason)],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())
        # Tag the finish chunk with the engine label, matching _handle_stream
        # so UI/telemetry consumers see the same field on the tools path.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = "cloud" if use_cloud else "ollama"
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
):
    """Stream response using SSE format."""
    from openjarvis.server.cloud_router import (
        is_cloud_model,
        stream_cloud,
        stream_local,
    )

    messages = _to_messages(req.messages)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # Route directly to the right backend — bypasses engine routing entirely
    # so broken MultiEngine state can never misdirect requests.
    use_cloud = is_cloud_model(model)

    async def generate():
        # Send role chunk first
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(role="assistant"),
                )
            ],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        try:
            # Cloud models → direct cloud API (reads keys from disk).
            # Local models → engine.stream() first so mock engines work in
            # tests.  Fall back to stream_local() only when the engine would
            # mis-route the request to a cloud backend (MultiEngine routing
            # confusion), which is detected by checking the routed engine's
            # is_cloud attribute.
            if use_cloud:
                token_iter = stream_cloud(
                    model, messages, req.temperature, req.max_tokens
                )
            else:
                # Use engine.stream() by default (preserves mock-engine
                # compatibility in tests).  Only fall back to stream_local()
                # when a real MultiEngine would mis-route the local model to a
                # cloud backend — detected via isinstance so mocks are not
                # accidentally matched.
                _use_local_fallback = False
                try:
                    from openjarvis.engine.multi import MultiEngine

                    _inner = getattr(engine, "_inner", engine)
                    if isinstance(_inner, MultiEngine):
                        _routed = _inner._engine_for(model)
                        if _routed is not None and getattr(_routed, "is_cloud", False):
                            _use_local_fallback = True
                except Exception:
                    pass
                if _use_local_fallback:
                    token_iter = stream_local(
                        model, messages, req.temperature, req.max_tokens
                    )
                else:
                    token_iter = engine.stream(
                        messages,
                        model=model,
                        temperature=req.temperature,
                        max_tokens=req.max_tokens,
                    )
            async for token in token_iter:
                chunk = ChatCompletionChunk(
                    id=chunk_id,
                    model=model,
                    choices=[
                        StreamChoice(
                            delta=DeltaMessage(content=token),
                        )
                    ],
                )
                yield f"data: {chunk.model_dump_json()}\n\n"
        except Exception as exc:
            # Surface errors as a content chunk so the frontend can
            # display them instead of silently failing.
            import logging

            logging.getLogger("openjarvis.server").error(
                "Stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError during generation: {exc}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        # Send finish chunk with usage data if available
        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(),
                    finish_reason="stop",
                )
            ],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())

        # Tag the finish chunk with the correct engine label.
        # We use the routing decision (use_cloud) directly rather than
        # unwrapping the engine chain, which can be in a broken state.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = "cloud" if use_cloud else "ollama"

        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()

        yield f"data: {_json.dumps(finish_dict)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.get("/v1/models")
async def list_models(request: Request) -> ModelListResponse:
    """List locally installed models (Ollama).

    Cloud models are not included here — they live in the Cloud Models tab
    of the UI and are selected there, not from this endpoint.
    """
    from openjarvis.server.cloud_router import is_cloud_model, list_local_models

    # Prefer engine.list_models() so mock engines work in tests.
    # Filter out any cloud model IDs that may appear via MultiEngine.
    # Fall back to direct Ollama query only when the engine returns nothing.
    engine = request.app.state.engine
    all_ids = engine.list_models()
    model_ids = [m for m in all_ids if not is_cloud_model(m)]
    if not model_ids:
        model_ids = await list_local_models()

    return ModelListResponse(
        data=[ModelObject(id=mid) for mid in model_ids],
    )


@router.post("/v1/models/pull")
async def pull_model(request: Request):
    """Pull / download a model from the Ollama registry."""
    body = await request.json()
    model_name = body.get("model", "").strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="'model' field is required")

    engine = request.app.state.engine
    engine_name = getattr(request.app.state, "engine_name", "")
    # Only Ollama supports pulling
    if engine_name != "ollama" and getattr(engine, "engine_id", "") != "ollama":
        raise HTTPException(
            status_code=501,
            detail="Model pulling is only supported with the Ollama engine",
        )

    import httpx as _httpx

    host = getattr(engine, "_host", "http://localhost:11434")
    client = _httpx.Client(base_url=host, timeout=600.0)
    try:
        resp = client.post(
            "/api/pull",
            json={"name": model_name, "stream": False},
        )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )
    finally:
        client.close()

    return {"status": "ok", "model": model_name}


@router.delete("/v1/models/{model_name:path}")
async def delete_model(model_name: str, request: Request):
    """Delete a model from Ollama."""
    engine = request.app.state.engine
    engine_name = getattr(request.app.state, "engine_name", "")
    if engine_name != "ollama" and getattr(engine, "engine_id", "") != "ollama":
        raise HTTPException(status_code=501, detail="Only supported with Ollama engine")

    import httpx as _httpx

    host = getattr(engine, "_host", "http://localhost:11434")
    client = _httpx.Client(base_url=host, timeout=30.0)
    try:
        resp = client.request(
            "DELETE",
            "/api/delete",
            json={"name": model_name},
        )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )
    finally:
        client.close()

    return {"status": "deleted", "model": model_name}


@router.post("/v1/cloud/reload")
async def reload_cloud_engine(request: Request):
    """Hot-reload cloud API keys and (re-)initialize the cloud engine.

    Called by the desktop app immediately after the user saves a cloud API
    key so that cloud models become available without a full app restart.
    """
    import os
    from pathlib import Path

    # Re-read ~/.openjarvis/cloud-keys.env and update the running process env.
    keys_path = Path.home() / ".openjarvis" / "cloud-keys.env"
    if keys_path.exists():
        for raw_line in keys_path.read_text().splitlines():
            line = raw_line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip()

    # Try to build a fresh CloudEngine.
    try:
        from openjarvis.engine.cloud import CloudEngine
        from openjarvis.engine.multi import MultiEngine

        cloud = CloudEngine()
        if not cloud.health():
            return {
                "status": "no_cloud",
                "message": "No cloud models available (check API keys)",
            }
    except Exception as exc:
        return {"status": "error", "message": str(exc)}

    # Locate the innermost engine, working through InstrumentedEngine layers.
    outer = request.app.state.engine
    inner = getattr(outer, "_inner", outer)

    if isinstance(inner, MultiEngine):
        # Replace or insert the cloud entry in the existing MultiEngine.
        new_engines = [(k, e) for k, e in inner._engines if k != "cloud"]
        new_engines.append(("cloud", cloud))
        inner._engines = new_engines
        inner._refresh_map()
    else:
        # Wrap the existing engine (which may be security-wrapped) with a new
        # MultiEngine that includes the cloud engine.
        engine_name = getattr(request.app.state, "engine_name", "local")
        new_multi = MultiEngine([(engine_name, inner), ("cloud", cloud)])
        if hasattr(outer, "_inner"):
            outer._inner = new_multi
        else:
            request.app.state.engine = new_multi
        request.app.state.engine_name = "multi"

    return {"status": "ok", "message": "Cloud engine reloaded"}


@router.get("/v1/savings")
async def savings(request: Request):
    """Return savings summary compared to cloud providers.

    Only includes telemetry from the current server session so that
    counters start at zero each time a new model + agent is launched.
    """
    from openjarvis.core.config import DEFAULT_CONFIG_DIR
    from openjarvis.server.savings import compute_savings, savings_to_dict
    from openjarvis.telemetry.aggregator import TelemetryAggregator

    db_path = DEFAULT_CONFIG_DIR / "telemetry.db"
    if not db_path.exists():
        empty = compute_savings(0, 0, 0)
        return savings_to_dict(empty)

    session_start = getattr(request.app.state, "session_start", None)

    agg = TelemetryAggregator(db_path)
    try:
        # current_methodology_only excludes pre-fix legacy rows from
        # the leaderboard's per-token efficiency numerator/denominator
        # — see the comment on _time_filter for the bimodal-Wh/token
        # background.
        summary = agg.summary(since=session_start, current_methodology_only=True)
        # Exclude cloud model tokens from savings — only local
        # inference counts toward cost savings.
        _cloud_prefixes = (
            "gpt-",
            "o1-",
            "o3-",
            "o4-",
            "claude-",
            "gemini-",
            "openrouter/",
        )
        local_models = [
            m
            for m in summary.per_model
            if not any(m.model_id.startswith(p) for p in _cloud_prefixes)
        ]
        result = compute_savings(
            prompt_tokens=sum(m.prompt_tokens for m in local_models),
            completion_tokens=sum(m.completion_tokens for m in local_models),
            total_calls=sum(m.call_count for m in local_models),
            session_start=session_start if session_start else 0.0,
            prompt_tokens_evaluated=sum(
                m.prompt_tokens_evaluated for m in local_models
            ),
        )
        return savings_to_dict(result)
    finally:
        agg.close()


@router.post("/v1/telemetry/reset")
async def reset_telemetry():
    """Clear all stored telemetry records.

    Useful after updating token-counting methodology — clears
    historical records that were computed under the old rules so
    that the savings dashboard and leaderboard submissions start
    fresh with corrected values.
    """
    from openjarvis.core.config import DEFAULT_CONFIG_DIR
    from openjarvis.telemetry.aggregator import TelemetryAggregator

    db_path = DEFAULT_CONFIG_DIR / "telemetry.db"
    if not db_path.exists():
        return {"status": "ok", "records_cleared": 0}

    agg = TelemetryAggregator(db_path)
    try:
        count = agg.clear()
    finally:
        agg.close()
    return {"status": "ok", "records_cleared": count}


@router.get("/v1/info")
async def server_info(request: Request):
    """Return server configuration: model, agent, engine."""
    agent = getattr(request.app.state, "agent", None)
    agent_id = getattr(agent, "agent_id", None) if agent else None
    # Fall back to configured agent name if agent didn't instantiate
    if agent_id is None:
        agent_id = getattr(request.app.state, "agent_name", None)
    return {
        "model": getattr(request.app.state, "model", ""),
        "agent": agent_id,
        "engine": getattr(request.app.state, "engine_name", ""),
    }


# ---------------------------------------------------------------------------
# MCP external servers (patch local Darius 2026-06-05 ; ecrase par git pull)
# Expose la config [tools.mcp] au frontend (page Connexions / MCP).
# ---------------------------------------------------------------------------


@router.get("/v1/mcp/servers")
async def list_mcp_servers(request: Request):
    """Liste les serveurs MCP externes configures (Cerveau, etc.). Rapide."""
    import json as _json

    cfg = getattr(request.app.state, "config", None)
    mcp = getattr(getattr(cfg, "tools", None), "mcp", None)
    enabled = bool(getattr(mcp, "enabled", False))
    raw = getattr(mcp, "servers", None) if mcp else None
    try:
        parsed = _json.loads(raw) if isinstance(raw, str) else (raw or [])
    except Exception:
        parsed = []
    servers = []
    for s in parsed:
        if isinstance(s, str):
            try:
                s = _json.loads(s)
            except Exception:
                continue
        if not isinstance(s, dict):
            continue
        if s.get("url"):
            transport, target = "http", s.get("url")
        elif s.get("command"):
            transport = "stdio"
            target = " ".join([s.get("command", "")] + list(s.get("args") or []))
        else:
            transport, target = "?", ""
        servers.append(
            {"name": s.get("name", "(sans nom)"), "transport": transport, "target": target}
        )
    return {"enabled": enabled, "servers": servers}


@router.post("/v1/mcp/servers/check")
async def check_mcp_servers(request: Request):
    """Teste la connexion aux serveurs MCP (lent : lance le pont). Compte les outils."""
    cfg = getattr(request.app.state, "config", None)
    mcp = getattr(getattr(cfg, "tools", None), "mcp", None)
    servers_raw = getattr(mcp, "servers", None) if mcp else None
    if not servers_raw:
        return {"connected": False, "tools": 0, "tool_names": []}
    # Force enabled pour tester a la demande meme si le chargement auto est coupe.
    class _ForcedMCP:
        enabled = True
        servers = servers_raw

    try:
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        tools, clients = load_mcp_tools_from_config(_ForcedMCP())
        names = [getattr(t.spec, "name", "?") for t in tools]
        for c in clients:
            try:
                c.close()
            except Exception:
                pass
        return {"connected": len(tools) > 0, "tools": len(tools), "tool_names": names}
    except Exception as exc:  # noqa: BLE001
        return {"connected": False, "tools": 0, "tool_names": [], "error": str(exc)[:200]}


# ---------------------------------------------------------------------------
# TTS endpoint (patch local Darius 2026-06-05 ; ecrase par git pull)
# Synthese vocale via edge-tts (voix FR neurales) pour que Dan parle dans l'UI.
# ---------------------------------------------------------------------------


@router.post("/v1/speech/tts")
async def speech_tts(request: Request):
    """Synthetise du texte en audio MP3 (edge-tts, voix FR neurale)."""
    from fastapi import Response

    body = await request.json()
    text = (body.get("text") or "").strip()
    voice = body.get("voice") or "fr-FR-HenriNeural"
    if not text:
        raise HTTPException(status_code=400, detail="'text' is required")
    # Limite de longueur defensive (eviter des syntheses enormes)
    text = text[:5000]
    try:
        import edge_tts

        communicate = edge_tts.Communicate(text, voice)
        audio = bytearray()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                audio.extend(chunk["data"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"TTS failed: {exc}")
    if not audio:
        raise HTTPException(status_code=502, detail="TTS returned no audio")
    return Response(content=bytes(audio), media_type="audio/mpeg")


@router.get("/health")
async def health(request: Request):
    """Health check endpoint."""
    engine = request.app.state.engine
    healthy = engine.health()
    if not healthy:
        raise HTTPException(status_code=503, detail="Engine unhealthy")
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Channel endpoints
# ---------------------------------------------------------------------------


@router.get("/v1/channels")
async def list_channels(request: Request):
    """List available messaging channels."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"channels": [], "message": "Channel bridge not configured"}
    channels = bridge.list_channels()
    return {"channels": channels, "status": bridge.status().value}


@router.post("/v1/channels/send")
async def channel_send(request: Request):
    """Send a message to a channel."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        raise HTTPException(status_code=503, detail="Channel bridge not configured")

    body = await request.json()
    channel_name = body.get("channel", "")
    content = body.get("content", "")
    conversation_id = body.get("conversation_id", "")

    if not channel_name or not content:
        raise HTTPException(
            status_code=400,
            detail="'channel' and 'content' are required",
        )

    ok = bridge.send(channel_name, content, conversation_id=conversation_id)
    if not ok:
        raise HTTPException(status_code=502, detail="Failed to send message")
    return {"status": "sent", "channel": channel_name}


@router.get("/v1/channels/status")
async def channel_status(request: Request):
    """Return channel bridge connection status."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"status": "not_configured"}
    return {"status": bridge.status().value}


# ---------------------------------------------------------------------------
# Voice endpoints — patch local (Darius, 2026-07-29)
#
# Pilotent le VoiceChannel (channels/voice_channel.py) : le sidecar Gemini
# Live vit dans un process separe, le serveur ne fait que start/stop/status
# et pousser du texte a dire. Volontairement PAS via config.channel
# .default_channel : le micro ne demarre jamais tout seul au boot.
# ---------------------------------------------------------------------------


def _voice(request: Request):
    """Singleton VoiceChannel sur app.state (cree au premier acces)."""
    vc = getattr(request.app.state, "voice_channel", None)
    if vc is None:
        from openjarvis.channels.voice_channel import VoiceChannel

        vc = VoiceChannel(bus=getattr(request.app.state, "bus", None))
        request.app.state.voice_channel = vc
    return vc


@router.get("/v1/voice/status")
async def voice_status(request: Request):
    """Etat du sidecar voix, gros grain + detail pour l'orbe du HUD.

    detail = {speaking, thinking, session} quand le sidecar repond ; absent
    sinon. L'orbe s'en sert pour vivre au rythme de la voix : rayonne quand
    Dan parle, s'accelere quand un outil travaille, respire quand il ecoute.
    """
    vc = _voice(request)
    status = vc.status().value
    payload = {"status": status}
    if status == "connected":
        detail = vc.state_detail()
        if detail:
            payload["detail"] = detail
    return payload


@router.post("/v1/voice/start")
async def voice_start(request: Request):
    """Demarre le sidecar voix (micro + session Gemini Live)."""
    vc = _voice(request)
    vc.connect()
    return {"status": vc.status().value}


@router.post("/v1/voice/stop")
async def voice_stop(request: Request):
    """Arrete le sidecar voix et libere le micro."""
    vc = _voice(request)
    vc.disconnect()
    return {"status": vc.status().value}


@router.post("/v1/voice/transcript")
async def voice_transcript_post(request: Request):
    """Recoit un tour vocal du sidecar (pont voix -> chat web, 2026-08-01).

    Tampon circulaire en memoire : l'interface web le lit et affiche la
    conversation vocale dans le chat. Sans ce pont, ce que Darius et Dan se
    disent a voix haute n'existait nulle part a l'ecran.
    """
    body = await request.json()
    turns = getattr(request.app.state, "voice_turns", None)
    if turns is None:
        turns = []
        request.app.state.voice_turns = turns
    import time as _time

    turns.append({
        "t": _time.time(),
        "user": (body.get("user") or "").strip(),
        "dan": (body.get("dan") or "").strip(),
    })
    del turns[:-200]  # borne : les 200 derniers tours suffisent
    return {"status": "ok"}


@router.get("/v1/voice/transcript")
async def voice_transcript_get(request: Request, after: float = 0.0):
    """Tours vocaux posterieurs a `after` (epoch). Poll par l'interface."""
    turns = getattr(request.app.state, "voice_turns", []) or []
    return {"turns": [t for t in turns if t["t"] > after]}


@router.post("/v1/voice/say")
async def voice_say(request: Request):
    """Fait dire un texte a voix haute (annonces serveur, fins de tache)."""
    body = await request.json()
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="'text' is required")
    ok = _voice(request).send("voice", text)
    if not ok:
        raise HTTPException(
            status_code=503,
            detail="Voice sidecar not connected (start it with /v1/voice/start)",
        )
    return {"status": "spoken"}


# ---------------------------------------------------------------------------
# Vision endpoints — patch local (Darius, 2026-08-04)
#
# Presence et identite devant l'ecran, produites par le capteur local
# bin/dan-vision.py (YuNet + SFace, 100 % hors ligne, aucune image stockee).
# Le capteur ecrit ~/.openjarvis/vision/state.json ; on le sert tel quel, avec
# un garde de fraicheur : un etat plus vieux que 30 s ne vaut rien (capteur
# mort), on renvoie stale au lieu d'affirmer une presence perimee.
# ---------------------------------------------------------------------------


def _vision_proc(request: Request):
    """Superviseur du capteur vision : un seul processus, relance a la demande."""
    import subprocess as _sp
    import sys as _sys

    proc = getattr(request.app.state, "vision_proc", None)
    if proc is not None and proc.poll() is None:
        return proc
    script = _os_path_vision()
    log = os.path.expanduser("~/.openjarvis/vision/sensor.log")
    try:
        fh = open(log, "a", encoding="utf-8", errors="replace")
    except Exception:
        fh = _sp.DEVNULL
    proc = _sp.Popen(
        [_sys.executable, script],
        stdin=_sp.DEVNULL, stdout=fh,
        stderr=_sp.STDOUT if fh is not _sp.DEVNULL else _sp.DEVNULL,
        creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0),
    )
    request.app.state.vision_proc = proc
    return proc


def _os_path_vision() -> str:
    return os.environ.get(
        "DAN_VISION_SCRIPT",
        r"C:\Users\Darius\AppData\Local\OpenJarvis\bin\dan-vision.py",
    )


@router.post("/v1/tool")
async def run_tool_direct(request: Request):
    """VOIE COURTE : execute UN outil, sans modele et sans boucle ReAct.

    Pose le 2026-08-05 apres mesure. La voix de Dan ne declarait que quatre
    outils et renvoyait tout le fond a l'orchestrator, qui rejoue ses 52
    schemas d'outils a CHAQUE tour de sa boucle, jusqu'a dix tours. Cout
    mesure avant le premier mot : 3,4 s au mieux, 5,5 s en mediane, 10,2 s au
    pire. Mark-XXXIX, lui, declarait ses 28 outils directement a la session
    Live et executait la fonction sur place : un seul aller-retour, et c'est
    la fluidite que Darius regrettait.

    Cette route rend cette vitesse SANS dupliquer les connexions MCP : le
    serveur reste le proprietaire unique des clients MCP, la voix ne fait que
    demander l'execution d'un outil nomme. Aucun LLM dans le chemin.

    Corps attendu : {"name": "search-cerveau", "arguments": {...}}
    """
    body = await request.json()
    nom = (body or {}).get("name", "")
    args = (body or {}).get("arguments") or {}
    agent = getattr(request.app.state, "agent", None)
    outils = getattr(agent, "_tools", None) or []
    for outil in outils:
        try:
            spec_nom = outil.spec.name
        except Exception:
            continue
        if spec_nom != nom:
            continue
        t0 = time.time()
        try:
            res = await asyncio.to_thread(outil.execute, **args)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                    "ms": int((time.time() - t0) * 1000)}
        return {
            "ok": bool(getattr(res, "success", True)),
            "content": getattr(res, "content", str(res)),
            "ms": int((time.time() - t0) * 1000),
        }
    return {"ok": False,
            "error": f"outil « {nom} » absent",
            "disponibles": [getattr(o.spec, "name", "?") for o in outils][:80]}


@router.get("/v1/tool")
async def list_tools_direct(request: Request):
    """Outils reellement charges. Sert a diagnostiquer un MCP absent.

    Il n'existait aucun moyen de savoir qu'un serveur MCP avait echoue :
    l'echec etait avale en un avertissement sur une console lancee en fenetre
    cachee. Darius decouvrait la panne en parlant a Dan, qui repondait « je ne
    peux pas », sans savoir que l'outil manquait vraiment.
    """
    agent = getattr(request.app.state, "agent", None)
    outils = getattr(agent, "_tools", None) or []
    return {"total": len(outils),
            "outils": sorted(getattr(o.spec, "name", "?") for o in outils)}


@router.post("/v1/vision/start")
async def vision_start(request: Request):
    """Demarre le capteur de presence (webcam locale)."""
    proc = _vision_proc(request)
    return {"status": "running", "pid": proc.pid}


@router.post("/v1/vision/stop")
async def vision_stop(request: Request):
    """Arrete le capteur et libere la webcam."""
    proc = getattr(request.app.state, "vision_proc", None)
    request.app.state.vision_proc = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    return {"status": "stopped"}


@router.get("/v1/presence")
async def presence():
    import json as _json
    import os as _os
    import time as _time

    path = _os.path.expanduser("~/.openjarvis/vision/state.json")
    try:
        state = _json.loads(open(path, encoding="utf-8").read())
    except Exception:
        return {"sensor": "off", "present": False, "authorized": False, "who": None}

    age = _time.time() - float(state.get("t", 0))
    if age > 30:
        return {"sensor": "stale", "age_s": round(age), "present": False,
                "authorized": False, "who": None}
    return {
        "sensor": "on",
        "age_s": round(age, 1),
        "present": bool(state.get("present")),
        "authorized": bool(state.get("authorized")),
        "who": state.get("who"),
        "faces": state.get("faces", 0),
        "others": state.get("others", 0),
    }


# ---------------------------------------------------------------------------
# Siri endpoint — patch local (Darius, 2026-08-02)
#
# Porte dediee au Raccourci iPhone « Dis Siri, Dan » : question en texte brut
# entrante, reponse en texte brut sortante, pour que le Raccourci n'ait AUCUN
# JSON a parser (Dicter le texte -> POST -> Enoncer le texte, 3 actions).
# Passe par le MEME orchestrator que tout le reste : un seul cerveau.
# ---------------------------------------------------------------------------


@router.post("/v1/siri")
async def siri_ask(request: Request):
    from starlette.responses import PlainTextResponse

    try:
        body = await request.json()
        question = (body.get("q") or "").strip()
    except Exception:
        question = (await request.body()).decode("utf-8", errors="replace").strip()
    if not question:
        return PlainTextResponse("Je n'ai pas entendu de question.", status_code=400)

    agent = getattr(request.app.state, "agent", None)
    if agent is None:
        return PlainTextResponse("Le cerveau n'est pas charge.", status_code=503)

    req = ChatCompletionRequest(
        model=getattr(request.app.state, "model", "") or "gemini-2.5-flash",
        messages=[ChatMessage(role="user", content=(
            "[Question orale de Darius via Siri. Ses notes, regles, projets et "
            "souvenirs vivent dans son vault : utilise search-cerveau avec des "
            "MOTS-CLES (pas la question entiere) puis read-note si besoin. "
            "Evite ask-cerveau (recuperation defaillante sur les questions "
            "naturelles, vecu) et jamais file_read sur un chemin devine. "
            "Reponds en 1 a 3 phrases faites pour etre LUES A VOIX HAUTE, "
            "sans markdown ni liste.] "
            + question
        ))],
        agent_mode=True,
        stream=False,
    )
    response = _handle_agent(
        agent,
        req.model,
        req,
        None,
        trace_store=getattr(request.app.state, "trace_store", None),
        bus=getattr(request.app.state, "bus", None),
    )
    text = (response.choices[0].message.content or "").strip() or "Je n'ai rien a repondre."
    return PlainTextResponse(text)


# ---------------------------------------------------------------------------
# Security scan endpoint
# ---------------------------------------------------------------------------


@router.get("/v1/security/scan")
async def security_scan():
    """Run a read-only security environment audit and return findings."""
    from openjarvis.cli.scan_cmd import PrivacyScanner

    scanner = PrivacyScanner()
    results = scanner.run_all()
    return {
        "has_warnings": any(r.status == "warn" for r in results),
        "has_failures": any(r.status == "fail" for r in results),
        "findings": [
            {
                "name": r.name,
                "status": r.status,
                "message": r.message,
                "platform": r.platform,
            }
            for r in results
        ],
    }


__all__ = ["router"]
