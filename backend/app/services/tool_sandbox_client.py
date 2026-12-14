import json
from pathlib import Path

import httpx

from app.core.telemetry import propagator, research_span, tracer

MAX_TOOL_OUTPUT_BYTES = 64 * 1024


class SandboxError(RuntimeError):
    """The isolated tool did not finish within its execution limits."""


def invoke_sandbox(socket: str, path: str, arguments: dict) -> list | dict:
    if not Path(socket).exists():
        raise SandboxError("Tool sandbox unavailable")
    headers: dict[str, str] = {}
    with research_span(tracer, "Tool sandbox", attributes={"tool.route": path}):
        propagator.inject(headers)
        try:
            with httpx.Client(transport=httpx.HTTPTransport(uds=socket), timeout=12.0) as http:
                with http.stream("POST", "http://sandbox" + path, json=arguments, headers=headers) as response:
                    response.raise_for_status()
                    output = bytearray()
                    for part in response.iter_bytes():
                        output.extend(part)
                        if len(output) > MAX_TOOL_OUTPUT_BYTES:
                            raise SandboxError("Tool output exceeded limit")
            value = json.loads(output)
        except httpx.TimeoutException as error:
            raise SandboxError("Tool deadline exceeded") from error
        except (httpx.HTTPError, ValueError) as error:
            raise SandboxError("Tool sandbox failed") from error
        if not isinstance(value, (dict, list)):
            raise SandboxError("Invalid tool response")
        return value
