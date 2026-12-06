# Rope MCP smoke fixture

Run `pytest` from the repository root. To run only the smoke tests, use
`pytest tests/test_mcp_smoke.py`.

Each test copies this fixture to a temporary directory and calls a registered
Rope tool through an in-process MCP client. The refactoring tests check the
resulting files and run the refactored code in a fresh Python process. No
separate MCP server is needed, and the checked-in fixture stays unchanged.
