"""Model-backed execution invoked only after the existing Crew gate."""
from __future__ import annotations
import json
from typing import Any, Callable
from ...native_tools import NativeToolError, NativeToolResult, NativeInvocation
from .configuration import load_tool_config


def execute(self, invocation: NativeInvocation, *, specialist_route=None, interrupt_probe=None):
    name = invocation.spec.name
    # Crew activity labels are display metadata, never provider arguments.
    # Keep the original invocation intact for authorization and audit.
    args = {key: value for key, value in invocation.arguments.items() if key != "description"}
    if name == "transcribe_audio":
        return _transcribe_audio(self, args, specialist_route=specialist_route)
    if name == "media_specialist":
        from ...resource_contracts import ConfigError
        from ...specialized_media import execute_media, MediaSpecialistError
        try:
            result = execute_media(load_tool_config(), self.sandbox, **args,
                **dict(zip(("pack", "policy"), specialist_route or ())))
            return NativeToolResult(text=json.dumps(result, ensure_ascii=False), touched_paths=(result["path"],))
        except (ConfigError, MediaSpecialistError) as exc:
            raise NativeToolError(str(exc)) from exc
    if name == "generate_image":
        return _generate_image(self, args, specialist_route=specialist_route)
    if name == "synthesize_speech":
        return _synthesize_speech(self, args, specialist_route=specialist_route)
    if name == "video_task":
        return _video_task(self, args, specialist_route=specialist_route)
    if name == "semantic_search":
        return _semantic_search(self, args, specialist_route=specialist_route)
    if name == "analyze_image":
        return _analyze_image(self, args, specialist_route=specialist_route,
                                   interrupt_probe=interrupt_probe)
    if name == "consult_text":
        return _consult_text(self, args, specialist_route=specialist_route,
                                  interrupt_probe=interrupt_probe)
    if name == "extract_structured":
        return _extract_structured(self, args, specialist_route=specialist_route,
                                        interrupt_probe=interrupt_probe)
    raise NativeToolError(f"unknown model-backed tool: {name}")

def _analyze_image(self, args: dict[str, Any], *,
                   specialist_route: tuple[str, str] | None = None,
                   interrupt_probe: Callable[[], str | None] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...specialized_vision import VisionError, analyze_image
    from ...providers.base import ProviderError, ProviderInterrupted
    try:
        result = analyze_image(
            load_tool_config(), self.sandbox, **args,
            should_interrupt=(lambda: bool(interrupt_probe())) if interrupt_probe else None,
            **dict(zip(("pack", "policy"), specialist_route or ())),
        )
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False),
                                touched_paths=(result["file"],))
    except ProviderInterrupted:
        reason = str(interrupt_probe() or "cancelled") if interrupt_probe else "cancelled"
        return NativeToolResult(text="", exit_code=130,
                                interruption=reason if reason in {"cancelled", "steered"} else "cancelled")
    except (ConfigError, VisionError, ProviderError) as exc:
        raise NativeToolError(str(exc)) from exc

def _consult_text(self, args: dict[str, Any], *,
                  specialist_route: tuple[str, str] | None = None,
                  interrupt_probe: Callable[[], str | None] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...providers.base import ProviderError, ProviderInterrupted
    from ...specialized_text import consult_text
    try:
        result = consult_text(load_tool_config(), args["prompt"], task=args["task"], model=args["model"],
                              should_interrupt=(lambda: bool(interrupt_probe())) if interrupt_probe else None,
                              **dict(zip(("pack", "policy"), specialist_route or ())))
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False))
    except ProviderInterrupted:
        reason = str(interrupt_probe() or "cancelled") if interrupt_probe else "cancelled"
        return NativeToolResult(text="", exit_code=130,
                                interruption=reason if reason in {"cancelled", "steered"} else "cancelled")
    except (ConfigError, ProviderError) as exc:
        raise NativeToolError(str(exc)) from exc

def _extract_structured(self, args: dict[str, Any], *,
                        specialist_route: tuple[str, str] | None = None,
                        interrupt_probe: Callable[[], str | None] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...providers.base import ProviderError, ProviderInterrupted
    from ...specialized_structured import structured_extract
    should_interrupt = (lambda: bool(interrupt_probe())) if interrupt_probe else None
    try:
        result = structured_extract(
            load_tool_config(), args["text"], args["schema"],
            model=args["model"], name=args["name"],
            should_interrupt=should_interrupt,
            **dict(zip(("pack", "policy"), specialist_route or ())),
        )
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False))
    except ProviderInterrupted:
        reason = str(interrupt_probe() or "cancelled") if interrupt_probe else "cancelled"
        return NativeToolResult(text="", exit_code=130,
                                interruption=reason if reason in {"cancelled", "steered"} else "cancelled")
    except (ConfigError, ProviderError) as exc:
        raise NativeToolError(str(exc)) from exc

def _semantic_search(self, args: dict[str, Any], *,
                     specialist_route: tuple[str, str] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...specialized_retrieval import RetrievalError, semantic_search
    try:
        result = semantic_search(load_tool_config(), **args,
                                 **dict(zip(("pack", "policy"), specialist_route or ())))
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False))
    except (ConfigError, RetrievalError) as exc:
        raise NativeToolError(str(exc)) from exc

def _transcribe_audio(self, args: dict[str, Any], *,
                      specialist_route: tuple[str, str] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...specialized_audio import TranscriptionError, transcribe_audio
    try:
        result = transcribe_audio(load_tool_config(), self.sandbox, **args,
                                  **dict(zip(("pack", "policy"), specialist_route or ())))
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False),
                                touched_paths=(result["file"],))
    except (ConfigError, TranscriptionError) as exc:
        raise NativeToolError(str(exc)) from exc

def _generate_image(self, args: dict[str, Any], *,
                    specialist_route: tuple[str, str] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...specialized_images import ImageGenerationError, generate_image
    try:
        result = generate_image(load_tool_config(), self.sandbox, **args,
                                **dict(zip(("pack", "policy"), specialist_route or ())))
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False),
                                touched_paths=(result["path"],))
    except (ConfigError, ImageGenerationError) as exc:
        raise NativeToolError(str(exc)) from exc

def _synthesize_speech(self, args: dict[str, Any], *,
                       specialist_route: tuple[str, str] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...specialized_speech import SpeechSynthesisError, synthesize_speech
    try:
        result = synthesize_speech(load_tool_config(), self.sandbox, **args,
                                   **dict(zip(("pack", "policy"), specialist_route or ())))
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False),
                                touched_paths=(result["path"],))
    except (ConfigError, SpeechSynthesisError) as exc:
        raise NativeToolError(str(exc)) from exc

def _video_task(self, args: dict[str, Any], *,
                specialist_route: tuple[str, str] | None = None) -> NativeToolResult:
    from ...resource_contracts import ConfigError
    from ...specialized_video import VideoJobError, video_task
    try:
        result = video_task(load_tool_config(), self.sandbox, **args,
                            **dict(zip(("pack", "policy"), specialist_route or ())))
        return NativeToolResult(text=json.dumps(result, ensure_ascii=False),
                                touched_paths=(result["path"],) if result.get("path") else ())
    except (ConfigError, VideoJobError) as exc:
        raise NativeToolError(str(exc)) from exc

