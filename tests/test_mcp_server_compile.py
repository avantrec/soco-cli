import ast
import os

import soco_cli


def test_mcp_server_compiles_on_python_35():
    # The entry point must reach main() and print the install hint on any Python
    path = os.path.join(os.path.dirname(soco_cli.__file__), "mcp_server.py")
    with open(path) as f:
        ast.parse(f.read(), feature_version=(3, 5))
