import json
from dataclasses import asdict

from ..tool import Registry, Result, parse_arguments


class ToolSearch:
    category = "read"

    def __init__(self, registry: Registry, *, read_only: bool = False) -> None:
        self._registry = registry
        self._read_only = read_only

    def name(self) -> str:
        return "tool_search"

    def description(self) -> str:
        return (
            "检索 MCP 工具并加载完整定义。用关键词搜索名称和描述，"
            "或用 select:工具名[,工具名] 精确选择。"
        )

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1},
                "max_results": {"type": "integer", "minimum": 1, "default": 5},
            },
            "required": ["query"],
        }

    async def execute(self, args: str) -> Result:
        values = parse_arguments(args)
        query = values["query"].strip()
        limit = values.get("max_results", 5)
        if not query or type(limit) is not int or limit < 1:
            return Result("需要非空查询和正整数 max_results", is_error=True)

        if query.startswith("select:"):
            requested = dict.fromkeys(name.strip() for name in query[7:].split(","))
            names = [
                name
                for name in requested
                if self._registry.is_deferred(name)
                and (not self._read_only or self._registry.is_read_only(name))
            ]
        else:
            names = self._ranked_names(query.casefold())
        selected = self._registry.activate(names[:limit])
        if not selected:
            return Result("未找到匹配的 MCP 工具")
        return Result(
            json.dumps([asdict(item) for item in selected], ensure_ascii=False)
        )

    def _ranked_names(self, query: str) -> list[str]:
        words = query.split()
        matches = []
        for name in self._registry.pending_names(read_only=self._read_only):
            tool = self._registry.get(name)
            assert tool is not None
            title = name.casefold()
            detail = tool.description().casefold()
            score = 10 * (query in title) + 5 * (query in detail)
            score += sum(3 * (word in title) + (word in detail) for word in words)
            if score:
                matches.append((score, name))
        matches.sort(key=lambda item: (-item[0], item[1]))
        return [name for _, name in matches]
