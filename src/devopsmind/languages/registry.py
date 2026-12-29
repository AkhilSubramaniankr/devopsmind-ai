LANGUAGE_REGISTRY = {
    ".py": ("Python", "ast"), ".pyi": ("Python", "ast"),
    ".java": ("Java", "regex"), ".js": ("JavaScript", "regex"),
    ".jsx": ("JavaScript", "regex"), ".mjs": ("JavaScript", "regex"),
    ".ts": ("TypeScript", "regex"), ".tsx": ("TypeScript", "regex"),
    ".cs": ("C#", "regex"), ".go": ("Go", "regex"),
    ".c": ("C", "regex"), ".h": ("C", "regex"),
    ".cpp": ("C++", "regex"), ".cc": ("C++", "regex"),
    ".cxx": ("C++", "regex"), ".hpp": ("C++", "regex"),
    ".hh": ("C++", "regex"), ".hxx": ("C++", "regex"),
    ".php": ("PHP", "regex"),
}

MANIFEST_MARKERS = {
    "requirements.txt": ("Python", "pip", None), "pyproject.toml": ("Python", "pip/poetry", None),
    "setup.py": ("Python", "setuptools", None), "Pipfile": ("Python", "pipenv", None),
    "pom.xml": ("Java", "Maven", None), "build.gradle": ("Java", "Gradle", None),
    "build.gradle.kts": ("Java", "Gradle", None), "package.json": ("JavaScript/TypeScript", "npm", None),
    "tsconfig.json": ("TypeScript", "npm", None), "composer.json": ("PHP", "Composer", None),
    "go.mod": ("Go", "Go modules", None), "CMakeLists.txt": ("C/C++", "CMake", None),
    "Makefile": ("C/C++", "Make", None), "Cargo.toml": ("Rust", "Cargo", None),
}

PROJECT_MARKERS = {
    "package.json": ["Node.js"], "angular.json": ["Angular"], "next.config.js": ["Next.js"],
    "next.config.mjs": ["Next.js"], "vite.config.ts": ["Vite"], "vue.config.js": ["Vue"],
    "requirements.txt": ["Python"], "manage.py": ["Django"], "pom.xml": ["Maven"],
    "build.gradle": ["Gradle"], "build.gradle.kts": ["Gradle"], "composer.json": ["PHP"],
    "go.mod": ["Go"], "CMakeLists.txt": ["CMake"], "Makefile": ["Make"],
}

TEST_MARKERS = {
    "pytest.ini": "pytest", "tox.ini": "pytest/tox", "package.json": "JavaScript test runner",
    "pom.xml": "JUnit/Maven", "build.gradle": "JUnit/Gradle", "phpunit.xml": "PHPUnit",
    "phpunit.xml.dist": "PHPUnit", "go.mod": "go test", "CMakeLists.txt": "CTest",
    "*.csproj": "dotnet test", "jest.config.js": "Jest", "jest.config.ts": "Jest",
    "vitest.config.ts": "Vitest", "vitest.config.js": "Vitest",
}
