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
        description="Cutory 편집안을 보고(44-1) 확인 영상을 만들어 보고(44-2) 고치는(44-3) 도구. 유료 Claude 호출은 하지 않는다.",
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

    def face_check(project_id: str, cut_numbers: list[int], unused_numbers: list[int] | None = None) -> str:
        return _run(tools.face_check, project_id, cut_numbers, unused_numbers)

    def cut_photos(project_id: str, cut_numbers: list[int], per_cut: int = 2) -> list[Any]:
        items = _run(tools.cut_photos, project_id, cut_numbers, per_cut)
        return [Image(data=item.data, format="jpeg") if isinstance(item, Photo) else item for item in items]

    def cut_clip(project_id: str, cut_numbers: list[int], photos_per_cut: int = 1) -> list[Any]:
        items = _run(tools.cut_clip, project_id, cut_numbers, photos_per_cut)
        return [Image(data=item.data, format="jpeg") if isinstance(item, Photo) else item for item in items]

    def save_edit(project_id: str, cuts: list[dict[str, Any]], reason: str) -> str:
        return _run(tools.save_edit, project_id, cuts, reason)

    def undo_edit(project_id: str) -> str:
        return _run(tools.undo_edit, project_id)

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
    server.add_tool(face_check, name="face_check", structured_output=False,
                    description=("컷(cut_numbers)과 안 쓴 장면(unused_numbers) 안에서 다영 얼굴이 좋음·보통·별로·흐림·얼굴 없음인 "
                                 "구간(원본 파일 안 초). 다영이 고른 얼굴 취향으로 배운 점수라 '별로·흐림'은 믿을 만한 빼기 후보, "
                                 "'좋음'은 약한 참고. 내용이 중요한 컷은 얼굴보다 내용을 따른다. 한 번에 30개까지, 처음엔 컷마다 몇 초 걸리고 "
                                 "그 뒤엔 저장된 결과를 쓴다. 편집안은 바꾸지 않는다."))
    server.add_tool(cut_photos, name="cut_photos", structured_output=False,
                    description=("컷 번호들의 사진(가로 320). per_cut 1~3장(1=가운데, 2=1/3·2/3, 3=앞·가운데·끝). "
                                 "한 번에 30컷까지."))
    server.add_tool(cut_clip, name="cut_clip", structured_output=False,
                    description=("고른 컷들을 순서대로 이어 붙인 720p 확인 영상을 임시 폴더에 만들고, 컷마다 소리 크기"
                                 "(평균·가장 큰 dB, 소리 없음·아주 조용함·찢어짐·앞 컷과 10dB 넘게 차이 경고)와 "
                                 "그 영상에서 뽑은 사진(가로 640, photos_per_cut 0~3장)을 돌려준다. 한 번에 20컷까지. "
                                 "편집안은 바꾸지 않는다."))
    server.add_tool(save_edit, name="save_edit", structured_output=False,
                    description=("새 편집안 전체를 순서대로 저장한다(빼기·순서 바꾸기·자르기·안 쓴 장면 넣기·효과). "
                                 "cuts의 항목마다 {cut: 지금 컷 번호} 또는 {unused: 안 쓴 장면 번호}, 선택으로 "
                                 "start/end(원본 파일 안 초), zoom('zoom'|'push'|null), "
                                 "texts([{kind:'react'|'narr', text(20자까지), at(컷 안 초)}], []=빼기), "
                                 "sounds([{name:'쿵'|'뿅'|'휙'|'띵'|'띠용'|'찰칵', at}], []=빼기). 효과를 안 주면 그대로 둔다. "
                                 "목록에 없는 컷은 빠진다. reason에 무엇을 왜 고쳤는지 한 줄. "
                                 "번호는 저장 직전의 edit_plan 기준. 한 번의 되돌리기로 편집안·효과가 함께 돌아온다. AI 호출 없음."))
    server.add_tool(undo_edit, name="undo_edit", structured_output=False,
                    description="마지막 고치기(앱의 ↶와 같음)를 되돌린다. 최근 10번까지.")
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
