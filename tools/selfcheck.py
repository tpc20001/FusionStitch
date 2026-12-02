"""CI：找 self._xxx 用到、可是這個 class（和它在同檔的父 class）裡沒有定義的名字（例如方法放錯 class）。有就不發."""
import ast
import glob
import os
import sys

bad = []
for fn in sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "app", "*.py"))):
    t = ast.parse(open(fn, encoding="utf-8").read())
    classes = {c.name: c for c in ast.walk(t) if isinstance(c, ast.ClassDef)}

    def defined(c):
        names = set()
        for n in ast.walk(c):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(n.name)
            elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self" \
                    and isinstance(n.ctx, (ast.Store, ast.Del)):
                names.add(n.attr)
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "setattr" and len(n.args) > 1 \
                    and isinstance(n.args[0], ast.Name) and n.args[0].id == "self" and isinstance(n.args[1], ast.Constant):
                names.add(n.args[1].value)
            elif isinstance(n, ast.Assign):
                names |= {tg.id for tg in n.targets if isinstance(tg, ast.Name)}
        for b in c.bases:
            if isinstance(b, ast.Name) and b.id in classes and b.id != c.name:
                names |= defined(classes[b.id])
        return names
    for c in classes.values():
        d = defined(c)
        for n in ast.walk(c):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self" \
                    and isinstance(n.ctx, ast.Load) and n.attr.startswith("_") and not n.attr.startswith("__") \
                    and n.attr not in d:
                bad.append(f"{os.path.basename(fn)}:{n.lineno} {c.name} 用到 self.{n.attr}，可是沒有定義")
for b in sorted(set(bad)):
    print("SELFCHECK", b)
print("SELFCHECK", "OK" if not bad else f"{len(bad)} 個問題")
sys.exit(1 if bad else 0)
