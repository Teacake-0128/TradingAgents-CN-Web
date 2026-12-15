# 参与开发

在仓库根目录激活虚拟环境，使用 Python 3.12 或更高版本。

```bash
python -m pip install -e '.[dev]'
python -m pytest -q tests/test_a_share*.py tests/test_studio.py tests/test_web_reliability.py tests/test_workspace_local.py
python -m pytest -q
```

完整测试中的 OAuth 回调需要允许本地回环监听。使用干净环境，避免在测试时加载真实账户。提交时说明改动动机、复现步骤与测试结果。数据源请附模拟响应，网页改动请用虚构数据。保留上游标注，并在修改过的文件中注明变更。
