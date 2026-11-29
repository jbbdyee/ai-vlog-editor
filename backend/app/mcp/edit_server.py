"""TODO 44: stdio MCP server that hands Claude Code the Cutory edit tools.

Run by Claude Code from .mcp.json. It only speaks HTTP to the running Cutory
server (default http://127.0.0.1:8000), so starting it loads no DB or media model.
"""
from __future__ import annotations

from typing import Any

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

from backend.app.mcp.edit_tools import (
    CutoryEditTools,
    EditToolError,
    Photo,
    base_url_from_environment,
)

EDIT_SERVER_NAME = "cutory-edit"


def create_edit_server(tools: CutoryEditTools) -> MCPServer[Any]:
    server = MCPServer(
        EDIT_SERVER_NAME,
        version="0.1",
        description="Cutory 편집안을 보고(44-1) 고치는 도구. 유료 Claude 호출은 하지 않는다.",
        log_level="CRITICAL",
    )

    def list_projects() -> str:
        return _run(tools.list_projects)

    def edit_plan(project_id: str) -> str:
        return _run(tools.edit_plan, project_id)

    def unused_scenes(project_id: str) -> str:
        return _run(tools.unused_scenes, project_id)

    def scene_pick_notes(project_id: str) -> str:
        return _run(tools.scene_pick_notes, project_id)

    def cut_photos(project_id: str, cut_numbers: list[int], per_cut: int = 2) -> list[Any]:
        items = _run(tools.cut_photos, project_id, cut_numbers, per_cut)
        return [Image(data=item.data, format="jpeg") if isinstance(item, Photo) else item for item in items]

    server.add_tool(list_projects, name="list_projects", structured_output=False,
                    description="Cutory 프로젝트 목록(project_id, 이름, 원본 수).")
    server.add_tool(edit_plan, name="edit_plan", structured_output=False,
                    description=("지금 편집안의 컷 목록. 컷마다 번호, 완성 영상 안 시각, 길이, 원본 파일·구간, "
                                 "Claude 장면 고르기 점수(0~3), 대사, 화면 설명, 효과(확대·글자·효과음)."))
    server.add_tool(unused_scenes, name="unused_scenes", structured_output=False,
                    description="편집안에 안 들어간 장면 후보 목록(원본 구간, 길이, 점수, 대사).")
    server.add_tool(scene_pick_notes, name="scene_pick_notes", structured_output=False,
                    description=("저장된 Claude 장면 고르기 결과(TODO 43): 제목, 챕터, 장면마다 점수·무슨 일·이유, "
                                 "뺀 장면, 내 규칙. 읽기만 하며 Claude를 새로 부르지 않는다."))
    server.add_tool(cut_photos, name="cut_photos", structured_output=False,
                    description=("컷 번호들의 사진(가로 320). per_cut 1~3장(1=가운데, 2=1/3·2/3, 3=앞·가운데·끝). "
                                 "한 번에 30컷까지."))
    return server


def _run(fn, *args):
    try:
        return fn(*args)
    except EditToolError as error:  # an expected problem Claude can act on: let it read the message
        raise ToolError(str(error)) from None
    # anything else is a crash: MCPServer shows only "Error executing tool <name>" (no paths leak)


def main() -> None:
    client = httpx.Client(base_url=base_url_from_environment(), timeout=120.0)
    create_edit_server(CutoryEditTools(client)).run(transport="stdio")


if __name__ == "__main__":
    main()
