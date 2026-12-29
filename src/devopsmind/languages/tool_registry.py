import shutil
import importlib.util

LANGUAGE_TOOLS = {
    "Python": ["ruff", "bandit", "pytest"], "Java": ["mvn", "gradle", "checkstyle", "pmd"],
    "JavaScript": ["node", "npm", "npx", "eslint"], "TypeScript": ["tsc", "npm", "npx", "eslint"],
    "C#": ["dotnet"], "Go": ["go", "golangci-lint", "go vet"],
    "C": ["cmake", "ctest", "clang-tidy", "cppcheck"],
    "C++": ["cmake", "ctest", "clang-tidy", "cppcheck"],
    "PHP": ["php", "composer", "phpstan", "phpcs", "phpunit"],
}


def detect_tools(languages: list[str]) -> dict[str, dict[str, bool]]:
    result: dict[str, dict[str, bool]] = {}
    for language in languages:
        result[language] = {}
        for tool in LANGUAGE_TOOLS.get(language, []):
            if language == "Python":
                module_name = {"ruff": "ruff", "bandit": "bandit", "pytest": "pytest"}.get(tool)
                available = module_name is not None and importlib.util.find_spec(module_name) is not None
            elif tool == "go vet":
                available = shutil.which("go") is not None
            else:
                available = shutil.which(tool) is not None
            result[language][tool] = available
    return result
