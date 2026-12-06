'''轻量只读办公工具：本地笔记列表与读取

- 只读、本地、不联网；默认目录为系统临时目录下的 `hadali_notes`，不触碰真实用户文件；
- 根目录由工厂参数注入（D6），评测使用假工具，避免污染主程序数据目录；
- 仅接受文件名（`os.path.basename`），阻止路径穿越。
'''
import os
import tempfile

from langchain_core.tools import BaseTool, tool

# 默认笔记目录名（位于系统临时目录下）
OFFICE_NOTES_SUBDIR = "hadali_notes"
# 单篇笔记最多返回的字符数，避免超长内容污染上下文
MAX_NOTE_CHARS = 2000


def default_office_dir() -> str:
    '''默认笔记目录：系统临时目录 / hadali_notes'''
    return os.path.join(tempfile.gettempdir(), OFFICE_NOTES_SUBDIR)


def build_office_tools(base_dir: str | None = None) -> list[BaseTool]:
    '''构建办公工具组（只读），根目录可注入'''
    root = os.path.abspath(base_dir or default_office_dir())

    @tool
    def list_notes() -> str:
        """列出本地笔记目录中的笔记文件名（只读、不联网）。用户提到整理文档/笔记时使用。"""
        if not os.path.isdir(root):
            return "当前还没有可整理的笔记。"
        try:
            names = sorted(
                name for name in os.listdir(root)
                if os.path.isfile(os.path.join(root, name))
            )
        except OSError as exc:
            return f"笔记目录暂时打不开：{exc}"
        if not names:
            return "当前还没有可整理的笔记。"
        return "、".join(names)

    @tool
    def read_note(name: str) -> str:
        """读取本地笔记目录中指定文件的内容（只读、不联网）。参数 name 为文件名。"""
        filename = os.path.basename((name or "").strip())
        if not filename:
            return "请告诉我要读哪一篇笔记。"
        path = os.path.join(root, filename)
        if not os.path.isfile(path):
            return f"没找到《{filename}》。"
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read(MAX_NOTE_CHARS)
        except OSError as exc:
            return f"这篇笔记暂时打不开：{exc}"

    return [list_notes, read_note]
