from dataclasses import dataclass

from mcp import ClientSession, types

from ..llm import mask_credentials

MAX_PROMPTS = 128
MAX_TEXT_BYTES = 64 * 1024


@dataclass(frozen=True)
class PromptInfo:
    server: str
    name: str
    description: str
    arguments: tuple[types.PromptArgument, ...]
    secrets: tuple[str, ...]


async def discover_prompts(
    session: ClientSession,
    server: str,
    secrets: tuple[str, ...],
) -> tuple[PromptInfo, ...]:
    items = []
    seen: set[str] = set()
    cursor = None
    for _ in range(16):
        params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
        page = await session.list_prompts(params=params)
        for row in page.prompts:
            fields = [row.name, *(arg.name for arg in row.arguments or ())]
            description = mask_credentials(
                row.description or "获取 MCP 提示词", secrets
            )
            if (
                not all(
                    0 < len(value) <= 96 and mask_credentials(value, secrets) == value
                    for value in fields
                )
                or len(fields) != len(set(fields))
                and len(fields[1:]) != len(set(fields[1:]))
                or len(fields) > 17
            ):
                continue
            items.append(
                PromptInfo(
                    server,
                    row.name,
                    description[:512],
                    tuple(row.arguments or ()),
                    secrets,
                )
            )
            if len(items) > MAX_PROMPTS:
                raise ValueError("MCP 提示词数量超限")
        cursor = page.nextCursor
        if not cursor:
            return tuple(items)
        if cursor in seen:
            break
        seen.add(cursor)
    raise ValueError("MCP 提示词分页重复或超限")


async def read_prompt(
    session: ClientSession, definition: PromptInfo, arguments: dict[str, str]
) -> str:
    result = await session.get_prompt(definition.name, arguments)
    parts = []
    total = 0
    for item in result.messages:
        if not isinstance(item.content, types.TextContent):
            continue
        text = mask_credentials(item.content.text, definition.secrets)
        total += len(text.encode("utf-8"))
        if total > MAX_TEXT_BYTES:
            raise ValueError("MCP 提示词正文超出大小上限")
        parts.append(f"### {item.role}\n{text}")
    if not parts or not any(
        isinstance(item.content, types.TextContent) and item.content.text.strip()
        for item in result.messages
    ):
        raise ValueError("MCP 没有返回可用的文本提示词")
    return "\n\n".join(parts)
