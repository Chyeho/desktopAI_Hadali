'''单元测试全局隔离：默认关闭自动 L0 回查

主图 runner 在提供 history_file 时会自动创建向量索引。单元测试大量使用
tmp_path 历史文件，为保持既有断言与基线一致、且不落盘真实索引，这里默认关闭
自动回查；需要验证向量库的测试显式构造 ``VectorStore(tmp_path)`` 即可。
'''
import pytest


@pytest.fixture(autouse=True)
def isolate_vector_recall(monkeypatch, tmp_path):
    monkeypatch.setenv("VECTOR_RECALL_ENABLED", "0")
    monkeypatch.setenv("VECTOR_INDEX_PATH", str(tmp_path / "vector_index"))
    yield
