import ast
import re
from pathlib import Path

from src.devopsmind.languages.base import BaseLanguageAnalyzer
from src.devopsmind.languages.models import LanguageFileResult, ParseError


class PythonAnalyzer(BaseLanguageAnalyzer):
    language = "Python"

    def detect_source_files(self, repository_path: str | Path) -> list[Path]:
        root = Path(repository_path)
        return [p for p in root.rglob("*.py") if p.is_file()]

    def analyze_file(self, file_path: str | Path) -> LanguageFileResult:
        path = Path(file_path)
        result = LanguageFileResult(language=self.language, file_path=str(path), metadata={"parser": "ast"})
        try:
            code = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(code, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    result.imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    result.imports.append((node.module or "") + "." + ",".join(alias.name for alias in node.names))
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    result.functions.append({"name": node.name, "line": node.lineno, "kind": "async" if isinstance(node, ast.AsyncFunctionDef) else "function"})
                elif isinstance(node, ast.ClassDef):
                    result.classes.append({"name": node.name, "line": node.lineno})
        except (OSError, SyntaxError) as exc:
            result.parse_errors.append(ParseError(str(path), str(exc)))
        return result


class RegexLanguageAnalyzer(BaseLanguageAnalyzer):
    def __init__(self, language: str) -> None:
        self.language = language

    def detect_source_files(self, repository_path: str | Path) -> list[Path]:
        extensions = {
            "Java": {".java"}, "JavaScript": {".js", ".jsx", ".mjs"},
            "TypeScript": {".ts", ".tsx"}, "C#": {".cs"}, "Go": {".go"},
            "C": {".c", ".h"}, "C++": {".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"},
            "PHP": {".php"},
        }[self.language]
        root = Path(repository_path)
        return [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in extensions]

    def analyze_file(self, file_path: str | Path) -> LanguageFileResult:
        path = Path(file_path)
        result = LanguageFileResult(language=self.language, file_path=str(path), metadata={"parser": "regex-fallback", "semantic_analysis": "partial"})
        if self.language == "Java":
            try:
                import javalang
                tree = javalang.parse.parse(path.read_text(encoding="utf-8", errors="replace"))
                package_name = tree.package.name if tree.package else None
                result.imports = [item.path for item in tree.imports]
                result.metadata = {"parser": "javalang", "semantic_analysis": "structural", "package": package_name}
                for _, type_decl in tree.filter(javalang.tree.TypeDeclaration):
                    kind = "interface" if isinstance(type_decl, javalang.tree.InterfaceDeclaration) else "enum" if isinstance(type_decl, javalang.tree.EnumDeclaration) else "class"
                    item = {"name": type_decl.name, "line": getattr(type_decl, "position", None).line if getattr(type_decl, "position", None) else None, "kind": kind}
                    if kind == "interface":
                        result.interfaces.append(item)
                    else:
                        result.classes.append(item)
                    if getattr(type_decl, "methods", None):
                        for method in type_decl.methods:
                            result.functions.append({"name": method.name, "line": getattr(method, "position", None).line if getattr(method, "position", None) else None, "kind": "constructor" if method.name == type_decl.name else "method", "class": type_decl.name})
                    if getattr(type_decl, "fields", None):
                        for field in type_decl.fields:
                            for declarator in field.declarators:
                                result.symbols.append({"name": declarator.name, "kind": "field", "class": type_decl.name, "type": str(field.type)})
                    extends = getattr(type_decl, "extends", None)
                    if extends:
                        result.relationships.append({"type": "EXTENDS", "source": type_decl.name, "target": str(extends)})
                    for interface in getattr(type_decl, "implements", None) or []:
                        result.relationships.append({"type": "IMPLEMENTS", "source": type_decl.name, "target": str(interface)})
                return result
            except ImportError:
                result.parse_errors.append(ParseError(str(path), "javalang parser unavailable"))
            except Exception as exc:
                result.parse_errors.append(ParseError(str(path), f"Java parse failed: {exc}"))
                return result
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            result.parse_errors.append(ParseError(str(path), str(exc)))
            return result

        if self.language == "C#":
            namespace_match = re.search(r"^namespace\s+([^;{]+)", text, re.MULTILINE)
            if namespace_match:
                result.metadata["package"] = namespace_match.group(1).strip()
        elif self.language == "Go":
            package_match = re.search(r"^package\s+(\w+)", text, re.MULTILINE)
            if package_match:
                result.metadata["package"] = package_match.group(1)
        elif self.language == "PHP":
            namespace_match = re.search(r"^namespace\s+([^;]+);", text, re.MULTILINE)
            if namespace_match:
                result.metadata["package"] = namespace_match.group(1).strip()
        elif self.language in {"JavaScript", "TypeScript"}:
            result.metadata["package"] = str(path.parent)

        patterns = {
            "Java": (r"(?:public\s+|protected\s+|private\s+)?(?:static\s+)?[\w<>\[\], ?]+\s+(\w+)\s*\([^;]*\)\s*\{", r"(?:class|interface|enum)\s+(\w+)"),
            "JavaScript": (r"(?:async\s+)?(?:function\s+(\w+)|(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)", r"(?:class\s+(\w+))"),
            "TypeScript": (r"(?:async\s+)?(?:function\s+(\w+)|(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*(?:async\s*)?\([^)]*\)\s*=>)", r"(?:class|interface)\s+(\w+)"),
            "C#": (r"(?:public|private|protected|internal).*?\s+(\w+)\s*\([^;]*\)\s*\{", r"(?:class|interface)\s+(\w+)"),
            "Go": (r"func\s+(?:\([^)]*\)\s*)?(\w+)\s*\([^)]*\)", r"type\s+(\w+)\s+struct"),
            "C": (r"^[\w*\s]+\s+(\w+)\s*\([^;]*\)\s*\{", r"(?:struct|typedef\s+struct)\s+(\w+)"),
            "C++": (r"^[\w:*<>,&\[\]\s]+\s+(\w+)\s*\([^;]*\)\s*(?:const)?\s*\{", r"(?:class|struct)\s+(\w+)"),
            "PHP": (r"function\s+(\w+)\s*\([^)]*\)", r"(?:class|interface)\s+(\w+)"),
        }[self.language]
        function_pattern, type_pattern = patterns
        for match in re.finditer(function_pattern, text, re.MULTILINE):
            name = next((group for group in match.groups() if group), match.group(0))
            line = text.count("\n", 0, match.start()) + 1
            result.functions.append({"name": name, "line": line, "kind": "function"})
        for match in re.finditer(type_pattern, text, re.MULTILINE):
            line = text.count("\n", 0, match.start()) + 1
            kind = "interface" if match.group(0).lstrip().startswith("interface") else "class"
            item = {"name": match.group(1), "line": line}
            (result.interfaces if kind == "interface" else result.classes).append(item)
        if self.language in {"Java", "JavaScript", "TypeScript", "C#", "Go", "C", "C++", "PHP"}:
            import_patterns = {
                "Java": r"^import\s+([^;]+);", "JavaScript": r"(?:from\s+[\"']([^\"']+)[\"']|require\([\"']([^\"']+)[\"']\))",
                "TypeScript": r"(?:from\s+[\"']([^\"']+)[\"']|import\s+[\"']([^\"']+)[\"'])", "C#": r"^using\s+([^;]+);",
                "Go": r"(?:^import\s+\(?|^\s*)[\"`]([^\"`]+)[\"`]", "C": r"^#include\s*[<\"]([^>\"]+)[>\"]",
                "C++": r"^#include\s*[<\"]([^>\"]+)[>\"]", "PHP": r"^use\s+([^;]+);",
            }
            result.imports = [next((g for g in match.groups() if g), match.group(0)) for match in re.finditer(import_patterns[self.language], text, re.MULTILINE)]
        return result


ANALYZERS = {"Python": PythonAnalyzer(), **{language: RegexLanguageAnalyzer(language) for language in ("Java", "JavaScript", "TypeScript", "C#", "Go", "C", "C++", "PHP")}}
