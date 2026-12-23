# tests/test_i18n.py
"""Guards for the per-component gettext catalogues.

The rules are the ones in docs/design/i18n.md: namespaced keys whose first
segment is the owning component, one component per key, every source key in
the English catalogue, no dead keys, literal template arguments, and a
complete, loadable catalogue for each shipped language.
"""

from __future__ import annotations

import ast
import fnmatch
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from babel.messages.catalog import Catalog, Message
from babel.messages.pofile import read_po

from rhosocial.cms.i18n import (
    COMPONENTS,
    LOCALES_DIR,
    SUPPORTED_LOCALES,
    translations,
)

PROJECT = Path(__file__).resolve().parent.parent
PACKAGE = PROJECT / "src/rhosocial/cms"
KEY = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
PLACEHOLDER = re.compile(r"%\((\w+)\)s")
COMPONENT_DIRS = tuple(sorted(path.name for path in LOCALES_DIR.iterdir() if path.is_dir()))

#: Keys that no source references, each with the reason it is kept. Empty: the
#: migration dropped the three stale entries instead of marking them.
DEAD_KEYS: dict[str, str] = {}

#: Arabic plural forms for n = 0/1/2 embed the number in the word ("مستندان"
#: already means two), so those forms never carried ``%(count)s``.
OMITTED_COUNT = frozenset({("ar", "web.documents.count"), ("ar", "web.editor.version_count")})


class Catalogue:
    """One parsed catalogue and the messages it holds."""

    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    @staticmethod
    def read(path: Path) -> Catalogue:
        with path.open("rb") as stream:
            return Catalogue(read_po(stream))

    @staticmethod
    def english(component: str) -> Catalogue:
        return Catalogue.read(LOCALES_DIR / component / "en/LC_MESSAGES/messages.po")

    def messages(self) -> Iterator[Message]:
        for message in self.catalog:
            if message.id:
                yield message

    def ids(self) -> set[str]:
        found: set[str] = set()
        for message in self.messages():
            if isinstance(message.id, tuple):
                found.update(message.id)
            elif isinstance(message.id, str):
                found.add(message.id)
        return found

    def is_plural(self, key: str) -> bool:
        message = self.catalog.get(key)
        assert message is not None
        return isinstance(message.id, tuple)

    @staticmethod
    def forms_of(string: str | list[str] | tuple[str, ...]) -> tuple[str, ...]:
        """One string or a plural form sequence as a tuple."""
        return (string,) if isinstance(string, str) else tuple(string)

    def forms(self) -> Iterator[tuple[str, str]]:
        """Every (key#form, translation) pair, one row per plural form."""
        for message in self.messages():
            key = message.id[0] if isinstance(message.id, tuple) else message.id
            string = message.string
            assert string is not None
            for index, form in enumerate(Catalogue.forms_of(string)):
                yield f"{key}#{index}", form


class KeySources:
    """Every literal key passed to gettext/ngettext in the package sources."""

    CALLS = frozenset({"gettext", "ngettext"})
    JINJA_CALL = re.compile(r"\b(gettext|ngettext)\(([^()]*)\)")
    QUOTED = re.compile(r'"([^"\\]*)"')

    @staticmethod
    def python() -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for path in sorted(PACKAGE.rglob("*.py")):
            if path.name == "i18n.py":
                # The lookup implementation delegates to a catalog; it is not
                # a message call site.
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            keys: set[str] = set()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else node.func.id if isinstance(node.func, ast.Name) else ""
                )
                if name not in KeySources.CALLS:
                    continue
                for argument in node.args:
                    assert isinstance(argument, ast.Constant) and isinstance(
                        argument.value, str
                    ), f"dynamic {name} argument in {path}:{node.lineno}"
                    assert KEY.match(
                        argument.value
                    ), f"not a key: {argument.value!r} in {path}:{node.lineno}"
                    keys.add(argument.value)
            if keys:
                found[str(path.relative_to(PROJECT))] = keys
        return found

    @staticmethod
    def arguments(text: str) -> list[str]:
        """Split a Jinja call's arguments on top-level commas."""
        parts: list[str] = []
        current: list[str] = []
        quoted = False
        for char in text:
            if char == '"':
                quoted = not quoted
            if char == "," and not quoted:
                parts.append("".join(current).strip())
                current = []
            else:
                current.append(char)
        parts.append("".join(current).strip())
        return parts

    @staticmethod
    def templates() -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for path in sorted((PACKAGE / "adapters/web/templates").glob("*.html")):
            text = path.read_text(encoding="utf-8")
            keys: set[str] = set()
            for match in KeySources.JINJA_CALL.finditer(text):
                name, arguments = match.group(1), match.group(2)
                parts = KeySources.arguments(arguments)
                # gettext(key); ngettext(singular, plural, n) -- n is dynamic.
                expected = 1 if name == "gettext" else 3
                assert len(parts) == expected, f"{name} arity in {path}: {arguments!r}"
                for part in parts[: expected - (0 if name == "gettext" else 1)]:
                    literal = KeySources.QUOTED.fullmatch(part)
                    assert literal, f"non-literal {name} argument in {path}: {part!r}"
                    assert KEY.match(literal.group(1)), f"not a key: {part!r} in {path}"
                    keys.add(literal.group(1))
            if keys:
                found[str(path.relative_to(PROJECT))] = keys
        return found

    @classmethod
    def all(cls) -> set[str]:
        result: set[str] = set()
        for group in (*cls.python().values(), *cls.templates().values()):
            result |= group
        return result


class TestCatalogueLayout:
    """Keys are namespaced, owned once, used, and complete in both directions."""

    def test_only_known_components_have_directories(self) -> None:
        assert set(COMPONENT_DIRS) <= set(COMPONENTS)

    def test_the_supported_locales_are_exactly_the_shipped_catalogues(self) -> None:
        shipped = {
            path.parent.parent.name for path in LOCALES_DIR.rglob("*/LC_MESSAGES/messages.po")
        }
        assert shipped == set(SUPPORTED_LOCALES)

    @pytest.mark.parametrize("component", COMPONENT_DIRS)
    def test_keys_are_namespaced_and_prefixed_by_the_component(self, component: str) -> None:
        for key in Catalogue.english(component).ids():
            assert KEY.match(key), (component, key)
            assert key.split(".")[0] == component, (component, key)

    def test_a_key_appears_in_exactly_one_component(self) -> None:
        owners: dict[str, str] = {}
        for component in COMPONENT_DIRS:
            for key in Catalogue.english(component).ids():
                assert key not in owners, (key, owners.get(key), component)
                owners[key] = component

    def test_every_source_key_exists_in_its_english_catalogue(self) -> None:
        known = {component: Catalogue.english(component).ids() for component in COMPONENT_DIRS}
        for key in KeySources.all():
            component = key.split(".")[0]
            assert key in known.get(component, set()), key

    def test_no_catalogue_key_is_unreferenced(self) -> None:
        used = KeySources.all()
        dead = {
            key
            for component in COMPONENT_DIRS
            for key in Catalogue.english(component).ids()
            if key not in used and key not in DEAD_KEYS
        }
        assert not dead, sorted(dead)
        assert set(DEAD_KEYS) <= {
            key for component in COMPONENT_DIRS for key in Catalogue.english(component).ids()
        }

    def test_template_arguments_are_literal_keys(self) -> None:
        assert KeySources.templates()

    @pytest.mark.parametrize("component", COMPONENT_DIRS)
    def test_the_pot_matches_the_english_catalogue(self, component: str) -> None:
        template = Catalogue.read(LOCALES_DIR / component / "messages.pot")
        assert template.ids() == Catalogue.english(component).ids()

    def test_package_data_includes_the_component_catalogues(self) -> None:
        data = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = data["tool"]["setuptools"]["package-data"]["rhosocial.cms"]
        for path in LOCALES_DIR.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(LOCALES_DIR.parent).as_posix()
            assert any(fnmatch.fnmatch(relative, pattern) for pattern in patterns), relative


class TestCatalogues:
    """Every component catalogue is complete, clean and loadable per language."""

    @pytest.mark.parametrize("component", COMPONENT_DIRS)
    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_each_catalogue_is_complete_and_loads(self, component: str, locale: str) -> None:
        path = LOCALES_DIR / component / locale / "LC_MESSAGES" / "messages.po"
        assert path.is_file(), path
        catalogue = Catalogue.read(path)

        assert not catalogue.catalog.fuzzy, (component, locale)
        assert catalogue.ids() == Catalogue.english(component).ids(), (component, locale)
        for message in catalogue.messages():
            assert message.string is not None, message.id
            if isinstance(message.id, tuple):
                assert isinstance(message.string, (list, tuple)), message.id
                assert len(message.string) == catalogue.catalog.num_plurals, message.id
                assert all(message.string), message.id
            else:
                assert message.string, message.id

        loaded = translations(component, locale)
        source = Catalogue.english(component)
        first = next(key for key in sorted(source.ids()) if not source.is_plural(key))
        assert loaded.gettext(first) not in ("", first), (component, locale, first)

    @pytest.mark.parametrize("component", COMPONENT_DIRS)
    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_no_catalogue_contains_replacement_characters(
        self, component: str, locale: str
    ) -> None:
        path = LOCALES_DIR / component / locale / "LC_MESSAGES" / "messages.po"
        assert "\ufffd" not in path.read_text(encoding="utf-8")

    @pytest.mark.parametrize("component", COMPONENT_DIRS)
    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_no_catalogue_contains_console_mojibake(self, component: str, locale: str) -> None:
        source = dict(Catalogue.english(component).forms())
        catalogue = Catalogue.read(LOCALES_DIR / component / locale / "LC_MESSAGES" / "messages.po")
        for name, form in catalogue.forms():
            if "?" in source.get(name, "?"):
                continue
            assert "?" not in form, (component, locale, name)

    @pytest.mark.parametrize("component", COMPONENT_DIRS)
    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_placeholders_match_the_english_source(self, component: str, locale: str) -> None:
        catalogue = Catalogue.read(LOCALES_DIR / component / locale / "LC_MESSAGES" / "messages.po")
        for message in catalogue.messages():
            key = message.id[0] if isinstance(message.id, tuple) else message.id
            source = Catalogue.english(component).catalog.get(message.id)
            assert source is not None
            assert source.string is not None
            source_forms = Catalogue.forms_of(source.string)
            wanted: set[str] = set()
            for form in source_forms:
                wanted |= set(PLACEHOLDER.findall(form))
            assert message.string is not None
            forms = Catalogue.forms_of(message.string)
            for index, form in enumerate(forms):
                got = set(PLACEHOLDER.findall(form))
                if (locale, key) in OMITTED_COUNT and index <= 2:
                    assert got <= wanted, (component, locale, key, got, wanted)
                else:
                    assert got == wanted, (component, locale, key, got, wanted)


class TestEditorCanvasStrings:
    """The hybrid canvas has one translated string per hook, in every language."""

    KEYS: tuple[str, ...] = (
        "web.editor.canvas_label",
        "web.editor.canvas_hint",
        "web.editor.block_toolbar",
        "web.editor.block_view",
        "web.editor.edit_block",
        "web.editor.done_editing",
        "web.editor.block_settings",
        "web.editor.insert_here",
        "web.editor.conflict_help",
        "web.editor.slash_hint",
    )

    def test_every_canvas_key_is_used_in_the_editor_template(self) -> None:
        source = KeySources.templates()
        editor = next(keys for name, keys in source.items() if Path(name).name == "editor.html")
        english = Catalogue.english("web").ids()
        for key in self.KEYS:
            assert key in editor, key
            assert key in english, key

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_every_canvas_key_is_translated(self, locale: str) -> None:
        catalogue = Catalogue.read(LOCALES_DIR / "web" / locale / "LC_MESSAGES" / "messages.po")
        for key in self.KEYS:
            message = catalogue.catalog.get(key)
            assert message is not None, (locale, key)
            assert message.string, (locale, key)

    def test_the_pot_carries_every_canvas_key(self) -> None:
        template = Catalogue.read(LOCALES_DIR / "web" / "messages.pot")
        for key in self.KEYS:
            assert key in template.ids(), key
