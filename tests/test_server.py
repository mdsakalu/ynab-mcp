from ynab_mcp_server import server


def test_server():
    assert server.mcp.name == "ynab-mcp"
