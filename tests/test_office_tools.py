"""单元测试：轻量只读办公工具（T3 / D5、D6）"""
from backend.agent.tools.notes import build_office_tools, default_office_dir


def _tools(base_dir: str):
    tools = build_office_tools(base_dir)
    return {tool.name: tool for tool in tools}


class TestOfficeTools:
    def test_default_dir_is_temp(self):
        assert "hadali_notes" in default_office_dir()

    def test_list_notes_empty_dir(self, tmp_path):
        tools = _tools(str(tmp_path))
        assert "没有" in tools["list_notes"].invoke({})

    def test_list_and_read_note(self, tmp_path):
        (tmp_path / "周报.txt").write_text("本周完成了三件事", encoding="utf-8")
        tools = _tools(str(tmp_path))

        listed = tools["list_notes"].invoke({})
        assert "周报.txt" in listed

        content = tools["read_note"].invoke({"name": "周报.txt"})
        assert content == "本周完成了三件事"

    def test_read_missing_note(self, tmp_path):
        tools = _tools(str(tmp_path))
        assert "没找到" in tools["read_note"].invoke({"name": "不存在.txt"})

    def test_path_traversal_blocked(self, tmp_path):
        outside = tmp_path / "secret.txt"
        outside.write_text("不应被读取", encoding="utf-8")
        notes_dir = tmp_path / "notes"
        notes_dir.mkdir()
        tools = _tools(str(notes_dir))

        result = tools["read_note"].invoke({"name": "../secret.txt"})
        assert "不应被读取" not in result
        assert "没找到" in result
