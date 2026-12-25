# tests/test_configuration_shape.py
"""Deployment values are configuration by SHAPE, not by value.

Three structural invariants (see deploy/CONFIGURATION-POLICY.md):

1. One reader: `os.environ` / `os.getenv` appears only in the modules that own
   configuration (settings / config / serve).
2. No default outside settings: a parameter that carries a deployment value
   (cookie, issuer, audience, resource, login/public URL, domain, bind
   host/port, schema, secret, certificate path) may not have a default unless
   it is declared in a settings module.
3. Names are owned by the platform: every environment name a settings module
   reads is composed `<BRAND>_CMS_<FIELD>` from the one bootstrap variable
   `APP_BRAND` (default `RHOSOCIAL`). A literal handed straight to
   `os.environ` / `os.getenv` therefore has to start with the default brand (or
   be `APP_BRAND` itself), and a field name handed to the settings helper is
   bare -- the helper supplies the brand and the application segment. A
   pre-brand `CMS_<FIELD>` literal is a mistake and fails wherever it appears.

All three are independent of the literal, so a future hardcoded value fails the
guard wherever it appears, whatever it says.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

#: Modules allowed to read the environment (rule 1).
ENV_READERS = ("config", "settings", "serve", "cli")

#: The bootstrap variable composing every other name (rule 5).
BRAND_VARIABLE = "APP_BRAND"

#: The brand a deployment gets when it says nothing (rule 5).
DEFAULT_BRAND = "RHOSOCIAL"

#: The application segment every setting in this repository carries (rule 5).
APP_SEGMENT = "CMS"

#: Helper methods whose argument is a bare settings field, not a variable name.
FIELD_READERS = ("boolean", "csv", "integer", "number", "optional", "text")

#: A name from before branding: `CMS_<FIELD>`.
PRE_BRAND_NAME = re.compile(rf"^{APP_SEGMENT}_[A-Z][A-Z0-9_]*$")

#: Parameter names that carry a deployment value (rule 2).
VALUE_NAME_PARTS = (
    "cookie",
    "issuer",
    "audience",
    "resource",
    "jwks",
    "login_url",
    "public_url",
    "domain",
    "bind_host",
    "bind_port",
    "schema",
    "secret",
    "cert",
    "samesite",
)


class Module:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.text = path.read_text(encoding="utf-8-sig")
        self.tree = ast.parse(self.text)

    @property
    def is_env_reader(self) -> bool:
        return self.path.stem.startswith(ENV_READERS)

    def environment_reads(self) -> list[int]:
        accesses: list[int] = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv"):
                if isinstance(node.value, ast.Name) and node.value.id == "os":
                    accesses.append(node.lineno)
            elif isinstance(node, ast.Name) and node.id == "environ":
                accesses.append(node.lineno)
        return accesses

    def defaulted_deployment_parameters(self) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        for node in ast.walk(self.tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            arguments = node.args
            positional = list(arguments.posonlyargs) + list(arguments.args)
            defaults = [None] * (len(positional) - len(arguments.defaults))
            defaults += list(arguments.defaults)
            for parameter, default in zip(positional, defaults, strict=False):
                if self._carries_a_value(default) and self._is_deployment_value(parameter.arg):
                    found.append((parameter.arg, parameter.lineno))
            for parameter, default in zip(
                arguments.kwonlyargs, arguments.kw_defaults, strict=False
            ):
                if self._carries_a_value(default) and self._is_deployment_value(parameter.arg):
                    found.append((parameter.arg, parameter.lineno))
        return found

    def environment_name_literals(self) -> list[tuple[str, int, str]]:
        """Literals used as environment names, and how they reach the environment.

        ``kind`` is ``"direct"`` when a literal is handed straight to
        ``os.environ`` / ``os.getenv`` (it must be branded itself), and
        ``"field"`` when a bare field name is handed to the settings helper
        (the helper composes the brand and the application segment).
        """
        found: list[tuple[str, int, str]] = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                kind = self._environment_call_kind(node.func)
                if kind is not None:
                    literal = self._first_string(node)
                    if literal is not None:
                        found.append((literal, node.lineno, kind))
            elif isinstance(node, ast.Subscript):
                if self._is_environ(node.value):
                    literal = self._constant_string(node.slice)
                    if literal is not None:
                        found.append((literal, node.lineno, "direct"))
        return found

    def pre_brand_name_literals(self) -> list[tuple[str, int]]:
        """``CMS_<FIELD>`` literals, which no settings module may contain."""
        return [
            (node.value, node.lineno)
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and PRE_BRAND_NAME.fullmatch(node.value)
        ]

    @classmethod
    def _environment_call_kind(cls, func: ast.expr) -> str | None:
        if not isinstance(func, ast.Attribute):
            return None
        if func.attr in FIELD_READERS:
            return "field"
        if func.attr == "getenv":
            return "direct"
        if func.attr == "get" and cls._is_environ(func.value):
            return "direct"
        return None

    @staticmethod
    def _is_environ(node: ast.expr) -> bool:
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        )

    @classmethod
    def _first_string(cls, call: ast.Call) -> str | None:
        if not call.args:
            return None
        return cls._constant_string(call.args[0])

    @staticmethod
    def _constant_string(node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    @staticmethod
    def _carries_a_value(default) -> bool:
        """A default counts when it is a real value, not "unset"."""
        if isinstance(default, ast.Constant):
            return default.value not in (None, "", Ellipsis)
        return default is not None

    @staticmethod
    def _is_deployment_value(name: str) -> bool:
        return any(part in name for part in VALUE_NAME_PARTS)


class SourceScan:
    def __init__(self, path: Path = SRC) -> None:
        self._path = path

    def modules(self) -> list[Module]:
        return [
            Module(item) for item in self._path.rglob("*.py") if "__pycache__" not in item.parts
        ]


class TestConfigurationShape:
    def test_only_a_settings_module_reads_the_environment(self) -> None:
        offenders = [
            (module.path, module.environment_reads())
            for module in SourceScan().modules()
            if not module.is_env_reader and module.environment_reads()
        ]

        assert offenders == [], f"environment read outside a settings module: {offenders}"

    def test_no_deployment_parameter_has_a_default_outside_settings(self) -> None:
        offenders = [
            (module.path, name, line)
            for module in SourceScan().modules()
            if not module.is_env_reader
            for name, line in module.defaulted_deployment_parameters()
        ]

        assert offenders == [], f"defaulted deployment parameter: {offenders}"

    def test_environment_names_are_brand_composed_or_start_with_the_default_brand(
        self,
    ) -> None:
        offenders: list[tuple[Path, str, int]] = []
        for module in SourceScan().modules():
            if not module.is_env_reader:
                continue
            for name, line, kind in module.environment_name_literals():
                if kind == "direct":
                    branded = name == BRAND_VARIABLE or name.startswith(f"{DEFAULT_BRAND}_")
                    if not branded:
                        offenders.append((module.path, name, line))
                elif PRE_BRAND_NAME.fullmatch(name):
                    offenders.append((module.path, name, line))
            for name, line in module.pre_brand_name_literals():
                offenders.append((module.path, name, line))

        assert offenders == [], (
            "environment name is not composed from APP_BRAND "
            f"(<BRAND>_{APP_SEGMENT}_<FIELD>, default {DEFAULT_BRAND}): {offenders}"
        )
