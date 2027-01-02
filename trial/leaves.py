"""The names of Crew's settings files, for the full case. Reads the table as text."""
import ast, pathlib
tree = ast.parse(pathlib.Path(r"C:\trial\head\src\kiro_crew\sandbox_precreate.py").read_text("utf-8"))
for node in tree.body:
    if isinstance(node, ast.AnnAssign) and node.target.id == "_CREW_PRECREATE_READONLY_FILE_LEAVES":
        print("\n".join(leaf for leaf in ast.literal_eval(node.value) if "/" not in leaf))
