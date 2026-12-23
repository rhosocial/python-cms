# tests/test_content_rendering.py
"""Formulas, diagrams and code really render on the reading page.

The reading page must show a formula, a diagram container and highlighted
code, not the source text a block stored. These tests stay static and
server-side, like the rest of the Web suite: no browser, no login flow and a
real SQLite backend with a fake browser identity.

Two claims matter most here:

* ``latex``/``math`` renders MathML on the server, so the no-JavaScript path
  still shows a formula while the vendored KaTeX build (loaded only on pages
  that carry a formula) refines it in place.
* ``mermaid`` renders a container with a labelled, escaped source fallback and
  is replaced by the vendored Mermaid bundle only on pages that carry a
  diagram; ``code`` is highlighted on the server by ``language`` and falls back
  to a plain ``pre``; a ``markdown`` block is never highlighted as source, and
  a ``code`` block never interprets its own text as Markdown.

The projections are deliberately different: the feed gets the same server HTML
(MathML, the labelled diagram source) because it cannot run scripts, while the
Markdown and plain-text projections keep returning the authored source.
"""

from __future__ import annotations

import fnmatch
import re
import tomllib
from html.parser import HTMLParser
from pathlib import Path

import httpx
import pytest
from test_web_editor import Editor
from test_web_surface import WebShell, sqlite_shell

from rhosocial.cms.adapters.text.render import BlockTextRenderer
from rhosocial.cms.adapters.web.render import (
    BlockRenderer,
    CodeHighlighter,
    HtmlAllowlist,
    LatexMathML,
)
from rhosocial.cms.domain import (
    BlockList,
    CodeBlock,
    LatexBlock,
    MarkdownBlock,
    MathNode,
    MermaidBlock,
    ParagraphBlock,
    TextNode,
)

STATIC = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/adapters/web/static"
VENDOR = STATIC / "vendor"

FORMULA = r"\frac{a}{b} + \sum_{i=1}^{n} x_i"
DIAGRAM = "graph TD; A-->B;"


class Samples:
    """Block lists built for one rendering claim at a time."""

    @staticmethod
    def text(value: str) -> tuple[TextNode, ...]:
        return (TextNode(text=value),)

    @staticmethod
    def formula(display: bool = True, source: str = "E = mc^2") -> BlockList:
        return BlockList(root=(LatexBlock(id="x1", content=Samples.text(source), display=display),))

    @staticmethod
    def inline_formula(source: str = "x^2") -> BlockList:
        return BlockList(
            root=(
                ParagraphBlock(
                    id="p1",
                    content=(
                        TextNode(text="Value "),
                        MathNode(source=source),
                        TextNode(text=" is squared."),
                    ),
                ),
            )
        )

    @staticmethod
    def diagram(source: str = DIAGRAM) -> BlockList:
        return BlockList(root=(MermaidBlock(id="g1", content=Samples.text(source)),))

    @staticmethod
    def code(language: str | None, source: str) -> BlockList:
        return BlockList(
            root=(CodeBlock(id="c1", language=language, content=Samples.text(source)),)
        )

    @staticmethod
    def markdown(source: str) -> BlockList:
        return BlockList(root=(MarkdownBlock(id="m1", content=Samples.text(source)),))

    @staticmethod
    def paragraph(text: str = "Only prose here.") -> BlockList:
        return BlockList(root=(ParagraphBlock(id="p1", content=Samples.text(text)),))


class Page:
    """The two slices of a rendered reading page a test looks at."""

    @staticmethod
    def head(html: str) -> str:
        return html[: html.index("</head>")]

    @staticmethod
    def content(html: str) -> str:
        start = html.index('<div class="cms-content">')
        end = html.index("</article>", start)
        return html[start:end]

    @staticmethod
    def asset_urls(html: str) -> tuple[str, ...]:
        """Every local ``src``/``href`` the page head points at."""
        return tuple(
            match.group(1) for match in re.finditer(r'(?:href|src)="([^"]+)"', Page.head(html))
        )


class Cms:
    """Create a document through REST and read its Web page."""

    @staticmethod
    async def reading_page(
        shell: WebShell,
        client: httpx.AsyncClient,
        blocks: BlockList,
    ) -> str:
        created = await Editor.create(shell, client, blocks)
        document_id = created["document"]["id"]
        response = await client.get(
            f"{shell.base}/documents/{document_id}",
            cookies=shell.cookies(),
        )
        assert response.status_code == 200
        return response.text


class Markup:
    """Small HTML assertions over a parsed document, not over substrings."""

    class Elements(HTMLParser):
        """Collect opened element names and their attributes."""

        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.opened: list[tuple[str, dict[str, str]]] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            self.opened.append((tag, {name: value or "" for name, value in attrs}))

    @classmethod
    def elements(cls, html: str) -> list[tuple[str, dict[str, str]]]:
        parser = cls.Elements()
        parser.feed(html)
        parser.close()
        return parser.opened

    @classmethod
    def tags(cls, html: str) -> set[str]:
        return {tag for tag, _ in cls.elements(html)}

    @classmethod
    def attributes(cls, html: str, name: str) -> list[str]:
        return [attributes[name] for _, attributes in cls.elements(html) if name in attributes]


class TestFormulas:
    """A ``latex`` block renders Mathematics, not its source."""

    async def test_a_display_formula_renders_mathml(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.formula())

        content = Page.content(html)
        assert '<div class="cms-latex" data-display="true">' in content
        assert 'data-latex="E = mc^2"' in content
        # The formula itself is laid out, and the source is not visible text.
        assert "<math" in content
        assert "<mi>E</mi>" in content
        assert "<mo>=</mo>" in content
        assert ">E = mc^2<" not in content
        assert "<code>E = mc^2</code>" not in content

    async def test_a_formula_heavy_source_renders_structures(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.formula(source=FORMULA))

        content = Page.content(html)
        assert "<mfrac>" in content
        assert '<mo largeop="true" movablelimits="true">∑</mo>' in content
        assert "<munderover>" in content

    async def test_an_inline_math_node_renders_inside_prose(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.inline_formula())

        content = Page.content(html)
        assert '<span class="cms-math" data-latex="x^2">' in content
        assert '<math display="inline">' in content
        assert "<msup>" in content
        assert ">x^2<" not in content

    async def test_a_page_with_a_formula_loads_the_vendored_katex_build(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                with_math = await Cms.reading_page(shell, client, Samples.formula())
                without = await Cms.reading_page(shell, client, Samples.paragraph())

        assert "/web-assets/vendor/katex/katex.min.css" in Page.head(with_math)
        assert "/web-assets/math-init.js" in Page.head(with_math)
        assert "katex" not in Page.head(without)
        assert "math-init.js" not in Page.head(without)

    async def test_the_preview_page_loads_the_same_math_assets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Editor.create(shell, client, Samples.formula())
                document_id = created["document"]["id"]
                response = await client.get(
                    f"{shell.base}/documents/{document_id}/preview",
                    cookies=shell.cookies(),
                )

        assert response.status_code == 200
        assert "<math" in Page.content(response.text)
        assert "/web-assets/content.css" in Page.head(response.text)
        assert "/web-assets/math-init.js" in Page.head(response.text)


class TestWidenedSubset:
    """Formal-verification and linear-algebra notation becomes MathML."""

    DERIVATION = (
        r"\frac{\Gamma \vdash \varphi \quad \Gamma \vdash \psi}"
        r"{\Gamma \vdash \varphi \wedge \psi}"
    )
    BIG_OPERATORS = r"\sum_{i=1}^{n} \prod_{j=1}^{m} a_{ij} \quad \lim_{x \to 0} f(x)"
    BLOCK_MATRIX = r"\begin{bmatrix} A & B \\ C & D \end{bmatrix}"
    ALIGNED = (
        r"\begin{aligned} \Gamma &\vdash \varphi \\ \Gamma &\vdash \varphi \wedge \psi"
        r" \end{aligned}"
    )
    CASES = r"\begin{cases} x > 0 & \text{positive} \\ x \le 0 & \text{otherwise} \end{cases}"

    @staticmethod
    def mathml(source: str) -> str:
        converted = LatexMathML.mathml(source, display=True)
        assert converted is not None, source
        return converted

    def test_a_derivation_is_a_rule_with_two_premises(self) -> None:
        mathml = self.mathml(self.DERIVATION)

        assert mathml.count("<mfrac>") == 1
        assert "<mo>⊢</mo>" in mathml
        assert "<mo>∧</mo>" in mathml
        assert "<mi>Γ</mi>" in mathml
        assert '<mspace width="1em"></mspace>' in mathml

    def test_big_operators_take_limits_and_named_limits_do_too(self) -> None:
        mathml = self.mathml(self.BIG_OPERATORS)

        assert '<mo largeop="true" movablelimits="true">∑</mo>' in mathml
        assert '<mo largeop="true" movablelimits="true">∏</mo>' in mathml
        assert mathml.count("<munderover>") == 2
        assert "<munder><mi>lim</mi>" in mathml

    def test_a_block_matrix_is_a_fenced_table(self) -> None:
        mathml = self.mathml(self.BLOCK_MATRIX)

        assert "<mtable>" in mathml
        assert mathml.count("<mtr>") == 2
        assert mathml.count("<mtd>") == 4
        assert '<mo fence="true" stretchy="true">[</mo>' in mathml
        assert '<mo fence="true" stretchy="true">]</mo>' in mathml

    def test_an_aligned_proof_chain_is_two_aligned_columns(self) -> None:
        mathml = self.mathml(self.ALIGNED)

        assert '<mtable columnalign="right left"' in mathml
        assert mathml.count("<mtr>") == 2
        assert "<mo>⊢</mo>" in mathml

    def test_cases_are_a_left_brace_table(self) -> None:
        mathml = self.mathml(self.CASES)

        assert '<mo fence="true" stretchy="true">{</mo>' in mathml
        assert "<mtable" in mathml
        assert "<mtext>positive</mtext>" in mathml

    def test_quantifiers_and_turnstiles_render(self) -> None:
        mathml = self.mathml(r"\forall x \, (P(x) \models Q(x)) \vdash \exists y \, Q(y)")
        for glyph in ("∀", "∃", "⊨", "⊢"):
            assert f"<mo>{glyph}</mo>" in mathml
        assert '<mspace width="0.1667em"></mspace>' in mathml

        turnstiles = self.mathml(r"\vdash \dashv \models \vDash \Vdash \nvdash")
        for glyph in ("⊢", "⊣", "⊨", "⊩", "⊬"):
            assert f"<mo>{glyph}</mo>" in turnstiles

    def test_relations_and_modal_operators_render(self) -> None:
        mathml = self.mathml(
            r"\prec \succ \preceq \succeq \subset \subseteq \supset \supseteq"
            r" \in \notin \ni \top \bot \square \Box \Diamond \blacksquare \lozenge"
        )
        for glyph in ("≺", "≻", "⪯", "⪰", "⊂", "⊆", "⊃", "⊇", "∈", "∉", "∋"):
            assert f"<mo>{glyph}</mo>" in mathml
        for glyph in ("⊤", "⊥", "□", "◇", "■", "◊"):
            assert f"<mo>{glyph}</mo>" in mathml

    def test_arrays_declare_alignment_and_rules(self) -> None:
        mathml = self.mathml(r"\begin{array}{c|cr} a & b & c \\ \hline d & e & f \end{array}")

        assert 'columnalign="center center right"' in mathml
        assert 'columnlines="solid none"' in mathml
        assert 'rowlines="solid"' in mathml
        assert 'rowspacing="0.6em"' in mathml

    def test_environments_nest_inside_matrix_cells(self) -> None:
        mathml = self.mathml(
            r"\begin{bmatrix} \begin{pmatrix} 1 & 0 \\ 0 & 1 \end{pmatrix} & 0"
            r" \\ 0 & I \end{bmatrix}"
        )

        assert mathml.count("<mtable") == 2
        assert mathml.count("<mtr>") == 4
        assert '<mo fence="true" stretchy="true">(</mo>' in mathml

    def test_binomials_and_generalized_fractions(self) -> None:
        mathml = self.mathml(r"\binom{n}{k} + \genfrac{[}{]}{0pt}{}{a}{b}")

        assert mathml.count('<mfrac linethickness="0">') == 2
        assert '<mo fence="true" stretchy="true">[</mo>' in mathml

    def test_enclosures_accents_and_stacking(self) -> None:
        mathml = self.mathml(
            r"\boxed{x} + \underline{y} + \overline{z} + \hat{w} + \vec{v}"
            r" + \overbrace{a+b} + \underbrace{c} + \overset{\text{def}}{=}"
            r" + \stackrel{a}{b} + \underset{c}{d}"
        )

        assert '<menclose notation="box">' in mathml
        assert '<menclose notation="bottom">' in mathml
        assert '<mo stretchy="true">⏞</mo>' in mathml
        assert '<mo stretchy="true">⏟</mo>' in mathml
        assert '<mover accent="true">' in mathml
        assert '<mover accent="false">' in mathml
        assert '<munder accent="false">' in mathml

    def test_colours_keep_their_content_and_are_dropped(self) -> None:
        mathml = self.mathml(r"\textcolor{red}{x} + \color{#0af}{y} + \color{chartreuse}{z}")

        assert "mathcolor" not in mathml
        for letter in ("x", "y", "z"):
            assert f"<mi>{letter}</mi>" in mathml

    def test_fonts_primes_and_tags(self) -> None:
        mathml = self.mathml(
            r"\mathbb{R} \mathscr{L} \boldsymbol{\alpha} f''(x) E=mc^2 \tag*{(1)}"
            r" \label{eq:energy}"
        )

        for variant in ("double-struck", "script", "bold-italic"):
            assert f'mathvariant="{variant}"' in mathml
        assert "<mo>″</mo>" in mathml
        assert "<mtext>" in mathml
        assert "label" not in mathml

    def test_spacing_variants_and_arrows(self) -> None:
        mathml = self.mathml(r"a\,b\:c\;d\quad e\qquad f~g \dots \vdots \ddots")
        for width in ("0.1667em", "0.2222em", "0.2778em", "1em", "2em", "0.25em"):
            assert f'<mspace width="{width}"></mspace>' in mathml
        for glyph in ("…", "⋮", "⋱"):
            assert f"<mo>{glyph}</mo>" in mathml

        arrows = self.mathml(r"\to \mapsto \longrightarrow \longmapsto \nearrow \searrow")
        for glyph in ("→", "↦", "⟶", "⟼", "↗", "↘"):
            assert f"<mo>{glyph}</mo>" in arrows

    def test_the_bounds_are_wide_but_finite(self) -> None:
        assert LatexMathML.MAX_LENGTH == 64_000
        assert LatexMathML.MAX_DEPTH == 48
        assert LatexMathML.mathml("a" * 60_000, display=True) is not None
        assert LatexMathML.mathml("a" * 64_001, display=True) is None
        nested = "{" * 40 + "x" + "}" * 40
        assert LatexMathML.mathml(nested, display=True) is not None
        assert LatexMathML.mathml("{" * 60 + "x" + "}" * 60, display=True) is None

    async def test_the_samples_survive_the_page_projection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                LatexBlock(id="x1", content=Samples.text(self.DERIVATION), display=True),
                LatexBlock(id="x2", content=Samples.text(self.BLOCK_MATRIX), display=True),
                LatexBlock(id="x3", content=Samples.text(self.ALIGNED), display=True),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, blocks)

        content = Page.content(html)
        assert "<mfrac>" in content
        assert content.count("<mtable") == 2
        assert 'columnalign="right left"' in content
        assert "<mo>⊢</mo>" in content
        assert "<mo>∧</mo>" in content

    async def test_widened_elements_survive_the_sanitizer_on_the_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                LatexBlock(
                    id="x1",
                    content=Samples.text(r"\boxed{\underline{x}} + \textcolor{red}{y}"),
                    display=True,
                ),
                LatexBlock(
                    id="x2",
                    content=Samples.text(r"\begin{array}{c|c} a & b \\ \hline c & d \end{array}"),
                    display=True,
                ),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, blocks)

        content = Page.content(html)
        assert '<menclose notation="box">' in content
        assert '<menclose notation="bottom">' in content
        assert "mathcolor" not in content
        assert '<mtable columnalign="center center"' in content
        assert 'columnlines="solid"' in content
        assert 'rowlines="solid"' in content


class TestFailThrough:
    """A formula outside the server subset keeps its source for KaTeX."""

    OUTSIDE = r"\overleftarrow{a + b} \otimes \mathbb{C}"

    def test_an_outside_subset_display_formula_keeps_data_latex(self) -> None:
        rendered = str(BlockRenderer().render_blocks(Samples.formula(source=self.OUTSIDE)))

        assert "<math" not in rendered
        assert 'class="cms-math cms-math--source cms-math-display"' in rendered
        assert f'data-latex="{self.OUTSIDE}"' in rendered
        assert f"<code>$${self.OUTSIDE}$$</code>" in rendered

    def test_an_outside_subset_inline_formula_keeps_data_latex(self) -> None:
        blocks = Samples.inline_formula(source=self.OUTSIDE)

        rendered = str(BlockRenderer().render_blocks(blocks))

        assert "<math" not in rendered
        assert f'class="cms-math cms-math--source" data-latex="{self.OUTSIDE}"' in rendered
        assert f"<code>${self.OUTSIDE}$</code>" in rendered

    async def test_a_page_whose_only_formula_is_outside_the_subset_loads_katex(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.formula(source=self.OUTSIDE))

        content = Page.content(html)
        assert "/web-assets/math-init.js" in Page.head(html)
        assert "cms-math--source" in content
        assert f'data-latex="{self.OUTSIDE}"' in content
        assert "<math" not in content

    def test_the_module_typesets_every_source_attribute(self) -> None:
        script = (STATIC / "math-init.js").read_text(encoding="utf-8")

        assert 'const SOURCE_ATTRIBUTE = "data-latex";' in script
        assert "querySelectorAll(`[${SOURCE_ATTRIBUTE}]`)" in script
        assert "katex.render" in script


class TestDiagrams:
    """A ``mermaid`` block renders a container plus a labelled source fallback."""

    async def test_a_diagram_renders_a_container_with_its_source_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.diagram())

        content = Page.content(html)
        assert '<div class="cms-mermaid" data-mermaid-source="graph TD; A--&gt;B;">' in content
        assert 'class="cms-mermaid-fallback"' in content
        assert 'class="cms-mermaid-label"' in content
        assert '<pre><code class="language-mermaid">graph TD; A--&gt;B;</code></pre>' in content
        # No diagram is drawn on the server: the SVG can only come from the
        # vendored bundle, after the sanitised source.
        assert "<svg" not in content

    async def test_a_page_with_a_diagram_loads_the_vendored_mermaid_bundle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                with_diagram = await Cms.reading_page(shell, client, Samples.diagram())
                without = await Cms.reading_page(shell, client, Samples.paragraph())

        assert "/web-assets/mermaid-init.js" in Page.head(with_diagram)
        assert "mermaid-init.js" not in Page.head(without)
        assert "mermaid" not in Page.head(without)


class TestCode:
    """Code is highlighted by ``language`` and escaped first."""

    async def test_a_python_block_is_highlighted_and_escaped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = "def f(x):\n    return x < 1 and '<script>alert(1)</script>'"
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.code("python", source))

        content = Page.content(html)
        assert '<pre><code class="language-python">' in content
        assert '<span class="tok-keyword">def</span>' in content
        assert '<span class="tok-keyword">return</span>' in content
        assert '<span class="tok-string">' in content
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in content

    async def test_each_language_gets_the_tokens_of_its_own_lexer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                CodeBlock(id="c1", language="json", content=Samples.text('{"a": 1, "b": [true]}')),
                CodeBlock(id="c2", language="bash", content=Samples.text("echo $HOME")),
                CodeBlock(id="c3", language="sql", content=Samples.text("select id from t")),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, blocks)

        content = Page.content(html)
        assert '<span class="tok-key">"a"</span>' in content
        assert '<span class="tok-literal">true</span>' in content
        assert '<span class="tok-builtin">echo</span>' in content
        assert '<span class="tok-variable">$HOME</span>' in content
        assert re.search(r'<span class="tok-keyword">select</span>', content, re.IGNORECASE)

    async def test_an_unknown_language_falls_back_to_a_plain_pre(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(
                    shell, client, Samples.code("brainfuck", "++++ <x> & <y>")
                )

        content = Page.content(html)
        assert '<pre><code class="language-brainfuck">' in content
        assert "++++ &lt;x&gt; &amp; &lt;y&gt;</code></pre>" in content
        assert "tok-" not in content
        assert "&lt;x&gt;" in content
        assert "<x>" not in content

    async def test_a_formula_block_is_never_highlighted_as_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.formula())

        assert "tok-" not in Page.content(html)


class TestMarkdownVersusCode:
    """The two directions: a projection is not source, source is not a projection."""

    async def test_a_markdown_block_renders_formatting_and_no_highlighting(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(
                    shell, client, Samples.markdown("**bold** and `code`")
                )

        content = Page.content(html)
        assert "<strong>bold</strong>" in content
        assert "<code>code</code>" in content
        assert "tok-" not in content
        assert 'class="language-' not in content

    async def test_markdown_looking_like_source_is_still_not_highlighted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(
                    shell,
                    client,
                    Samples.markdown("def f():\n    return 1"),
                )

        content = Page.content(html)
        assert "def f():" in content
        assert "tok-" not in content

    async def test_a_code_block_is_never_interpreted_as_markdown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(
                    shell,
                    client,
                    Samples.code(None, "**bold** and `code`"),
                )

        content = Page.content(html)
        assert "**bold** and `code`" in content
        assert "<strong>" not in content

    async def test_a_code_block_whose_language_is_markdown_is_plain_source(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(
                    shell,
                    client,
                    Samples.code("markdown", "**bold**"),
                )

        content = Page.content(html)
        assert "**bold**" in content
        assert "<strong>" not in content
        assert "tok-" not in content


class TestHostileContent:
    """Every hostile payload stays text, whichever block carries it."""

    async def test_a_hostile_block_of_every_kind_cannot_escape(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                LatexBlock(
                    id="x1",
                    content=Samples.text(r"\href{javascript:alert(1)}{x}"),
                ),
                LatexBlock(id="x2", content=Samples.text('" onmouseover="alert(2)')),
                MermaidBlock(id="g1", content=Samples.text("</div><script>alert(3)</script>")),
                CodeBlock(
                    id="c1",
                    language="python",
                    content=Samples.text("</code></pre><script>alert(4)</script>"),
                ),
                MarkdownBlock(
                    id="m1",
                    content=Samples.text("<img src=x onerror=alert(5)> [bad](javascript:alert(6))"),
                ),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, blocks)

        content = Page.content(html)
        assert Markup.tags(content) & {"script", "svg"} == set()
        assert not Markup.attributes(content, "onerror")
        assert not Markup.attributes(content, "onmouseover")
        hrefs = Markup.attributes(content, "href")
        assert all(not value.lower().startswith("javascript:") for value in hrefs)
        assert "&lt;img src=x onerror=alert(5)&gt;" in content
        assert "alert(1)" in content
        assert 'href="javascript:' not in content

    async def test_the_allowlist_keeps_only_a_fixed_mathml_vocabulary(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<math display="evil"><mi mathvariant="evil">x</mi>'
            '<mo fence="maybe">(</mo><svg><script>alert(1)</script></svg></math>'
        )

        assert "<math>" in sanitized
        assert 'display="evil"' not in sanitized
        assert "<mi>x</mi>" in sanitized
        assert 'mathvariant="evil"' not in sanitized
        assert "<mo>(" in sanitized
        assert "<svg" not in sanitized
        assert "<script" not in sanitized

    async def test_the_formula_source_attribute_is_admitted_only_on_math(
        self,
    ) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<p data-latex="x">prose</p><span data-latex="x">math</span>'
        )

        assert "<p data-latex" not in sanitized
        assert "<p>prose</p>" in sanitized
        assert '<span data-latex="x">math</span>' in sanitized


class TestWidenedAllowlist:
    """New MathML vocabulary is admitted only through narrow grammars."""

    def test_enclosure_notations_are_a_fixed_vocabulary(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<menclose notation="box">a</menclose>'
            '<menclose notation="bottom">c</menclose>'
            '<menclose notation="box;background:url(javascript:alert(1))">b</menclose>'
        )

        assert '<menclose notation="box">a</menclose>' in sanitized
        assert '<menclose notation="bottom">c</menclose>' in sanitized
        assert "javascript" not in sanitized
        assert "url(" not in sanitized

    def test_mathcolor_is_never_admitted(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<mstyle mathcolor="#FF0000">a</mstyle>'
            '<mstyle mathcolor="red">b</mstyle>'
            '<mstyle mathcolor="expression(alert(1))">c</mstyle>'
        )

        assert "mathcolor" not in sanitized
        assert "expression" not in sanitized
        assert "<mstyle>a</mstyle>" in sanitized

    def test_table_attributes_accept_only_vocabulary_tokens(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<mtable columnalign="left center" columnlines="solid none" '
            'rowlines="solid" rowspacing="0.6em 1em">'
            "<mtr><mtd>x</mtd></mtr></mtable>"
            '<mtable columnalign="left;background:url(javascript:x)">'
            "<mtr><mtd>y</mtd></mtr></mtable>"
        )

        assert 'columnalign="left center"' in sanitized
        assert 'columnlines="solid none"' in sanitized
        assert 'rowlines="solid"' in sanitized
        assert 'rowspacing="0.6em 1em"' in sanitized
        assert "javascript" not in sanitized
        assert "background" not in sanitized

    def test_linethickness_is_a_fixed_vocabulary(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<mfrac linethickness="0">a</mfrac>'
            '<mfrac linethickness="expression(alert(1))">b</mfrac>'
        )

        assert 'linethickness="0"' in sanitized
        assert "expression" not in sanitized

    def test_the_widened_elements_still_admit_no_script_or_svg(self) -> None:
        sanitized = HtmlAllowlist.sanitize(
            '<menclose notation="box"><script>alert(1)</script></menclose>'
            '<mtable><mtr><mtd><svg onload="alert(2)"></svg></mtd></mtr></mtable>'
        )

        assert "<script" not in sanitized
        assert "<svg" not in sanitized
        assert "alert(2)" not in sanitized


class TestAssets:
    """Everything the page needs ships in the package and serves locally."""

    async def test_the_reading_page_assets_all_come_from_the_local_static_tree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = BlockList(
            root=(
                LatexBlock(id="x1", content=Samples.text("E = mc^2"), display=True),
                MermaidBlock(id="g1", content=Samples.text(DIAGRAM)),
            )
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, blocks)
                head = Page.head(html)
                urls = Page.asset_urls(html)
                for url in urls:
                    assert not url.startswith(("http://", "https://", "//")), url
                for path in (
                    "/web-assets/content.css",
                    "/web-assets/math-init.js",
                    "/web-assets/mermaid-init.js",
                    "/web-assets/vendor/katex/katex.min.css",
                    "/web-assets/vendor/katex/katex.js",
                    "/web-assets/vendor/katex/fonts/KaTeX_Main-Regular.woff2",
                    "/web-assets/vendor/mermaid/mermaid.esm.min.js",
                ):
                    response = await client.get(f"{shell.base}{path}")
                    assert response.status_code == 200, path
                    assert response.content, path
                module = await client.get(
                    f"{shell.base}/web-assets/vendor/mermaid/mermaid.esm.min.js"
                )
                assert "javascript" in module.headers["content-type"]
                font = await client.get(
                    f"{shell.base}/web-assets/vendor/katex/fonts/KaTeX_Main-Regular.woff2"
                )
                assert font.headers["content-type"].startswith("font/")
                assert "/web-assets/content.css" in head

    def test_every_katex_font_the_sheet_names_is_vendored(self) -> None:
        sheet = (VENDOR / "katex" / "katex.min.css").read_text(encoding="utf-8")
        names = set(re.findall(r"url\(fonts/([A-Za-z0-9_.-]+)\)", sheet))
        woff2 = sorted(name for name in names if name.endswith(".woff2"))
        assert woff2
        for name in woff2:
            assert (VENDOR / "katex" / "fonts" / name).is_file(), name

    def test_every_mermaid_chunk_the_bundle_names_is_vendored(self) -> None:
        bundle = VENDOR / "mermaid"
        modules = [bundle / "mermaid.esm.min.js", *sorted((bundle / "chunks").glob("*.js"))]
        assert len(modules) > 100
        references: set[str] = set()
        for module in modules:
            text = module.read_text(encoding="utf-8")
            references.update(re.findall(r'"\./(chunks/[A-Za-z0-9_.-]+\.js)"', text))
            references.update(re.findall(r'"chunks/([A-Za-z0-9_.-]+\.js)"', text))
            references.update(re.findall(r'from"\./([A-Za-z0-9_.-]+\.js)"', text))
        assert len(references) > 20
        missing = sorted(
            reference
            for reference in references
            if not (bundle / reference).is_file() and not (bundle / "chunks" / reference).is_file()
        )
        assert not missing

    def test_the_two_page_modules_import_only_relative_bundles(self) -> None:
        for script, target in (
            ("math-init.js", VENDOR / "katex" / "katex.js"),
            ("mermaid-init.js", VENDOR / "mermaid" / "mermaid.esm.min.js"),
        ):
            text = (STATIC / script).read_text(encoding="utf-8")
            assert target.is_file(), script
            for specifier in re.findall(r'from\s+"([^"]+)"', text):
                assert specifier.startswith("./"), specifier
                assert (STATIC / specifier).resolve().is_file(), specifier

    def test_the_content_sheet_styles_the_projection(self) -> None:
        sheet = (STATIC / "content.css").read_text(encoding="utf-8")

        for physical in (
            "margin-left",
            "margin-right",
            "padding-left",
            "padding-right",
            "float: left",
            "float: right",
            "text-align: left",
            "text-align: right",
        ):
            assert physical not in sheet, physical
        for selector in (
            ".cms-content .cms-latex",
            ".cms-content .cms-math",
            ".cms-content .cms-mermaid",
            ".cms-content pre",
            ".cms-content .tok-keyword",
            ".cms-content .tok-string",
        ):
            assert selector in sheet, selector
        assert "unicode-bidi: isolate" in sheet

    def test_cms_css_no_longer_owns_the_reading_projection(self) -> None:
        sheet = (STATIC / "cms.css").read_text(encoding="utf-8")

        assert ".cms-content {" not in sheet
        assert ".cms-content .cms-latex" not in sheet
        assert ".cms-content pre" not in sheet


class TestScrollContract:
    """A display formula scrolls inside its own box, never the page itself.

    The browser symptom this guards against: a formula that fits the column
    still grew a native horizontal scrollbar because the wrapper's padding and
    the formula number shared one flex line with the formula. The contract is
    now "the wrapper lays out a two-column row, only the formula span scrolls,
    and every grid ancestor may shrink to zero".
    """

    SELECTOR_WRAPPER = '.cms-content .cms-latex[data-display="true"] {'
    SELECTOR_SPAN = ".cms-content .cms-math-display {"

    @staticmethod
    def declarations(sheet: str, selector: str) -> str:
        """The declarations of one rule, so a property is checked on its owner."""
        start = sheet.index(selector)
        opening = sheet.index("{", start)
        closing = sheet.index("}", opening)
        return sheet[opening + 1 : closing]

    def test_the_display_wrapper_lays_the_row_out_without_scrolling(self) -> None:
        sheet = (STATIC / "content.css").read_text(encoding="utf-8")
        wrapper = self.declarations(sheet, self.SELECTOR_WRAPPER)

        assert "display: flex" in wrapper
        assert "align-items: center" in wrapper
        assert "gap: var(--space-3)" in wrapper
        assert "overflow: hidden" in wrapper
        # Inline padding was what pushed a fitting formula past the column.
        assert "padding-inline" not in wrapper
        # Nor does the wrapper claim space beside the formula.
        assert "margin" not in wrapper

    def test_only_the_formula_span_scrolls_and_may_shrink_to_nothing(self) -> None:
        sheet = (STATIC / "content.css").read_text(encoding="utf-8")
        span = self.declarations(sheet, self.SELECTOR_SPAN)

        assert "flex: 1 1 auto" in span
        assert "min-inline-size: 0" in span
        assert "max-inline-size: 100%" in span
        assert "overflow-x: auto" in span
        assert "overflow-y: hidden" in span
        assert "justify-content: safe center" in span
        child = self.declarations(sheet, ".cms-content .cms-math-display > * {")
        assert "flex: 0 0 auto" in child
        assert "margin: 0" in child

    def test_no_ancestor_lets_a_formula_widen_the_page(self) -> None:
        sheet = (STATIC / "content.css").read_text(encoding="utf-8")
        content = self.declarations(sheet, ".cms-content {")

        assert "grid-template-columns: minmax(0, 1fr)" in content
        assert "min-inline-size: 0" in content
        assert "min-inline-size: 0" in self.declarations(sheet, ".cms-content > * {")
        assert "min-inline-size: 0" in self.declarations(sheet, ".cms-content .cms-latex {")

    def test_the_scrollbar_is_thin_and_quiet(self) -> None:
        sheet = (STATIC / "content.css").read_text(encoding="utf-8")

        for owner in (".cms-content .cms-latex {", self.SELECTOR_SPAN):
            declarations = self.declarations(sheet, owner)
            assert "scrollbar-width: thin" in declarations
            assert "scrollbar-color: var(--border) transparent" in declarations
            assert "overscroll-behavior-inline: contain" in declarations
        webkit = self.declarations(sheet, ".cms-content .cms-latex::-webkit-scrollbar,")
        assert "height: 6px" in webkit
        thumb = self.declarations(sheet, ".cms-content .cms-latex::-webkit-scrollbar-thumb,")
        assert "background: var(--border)" in thumb
        track = self.declarations(sheet, ".cms-content .cms-latex::-webkit-scrollbar-track,")
        assert "background: transparent" in track

    def test_katex_display_margins_are_reset_inside_the_scroll_box(self) -> None:
        sheet = (STATIC / "content.css").read_text(encoding="utf-8")

        katex = self.declarations(sheet, ".cms-content .cms-math-display > .katex-display {")
        assert "margin: 0" in katex

    async def test_the_reading_page_marks_the_span_the_sheet_scrolls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        aligned = (
            r"\begin{aligned} \Gamma &\vdash \varphi \\"
            r" \Gamma &\vdash \psi \wedge \chi \end{aligned}"
        )
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(shell, client, Samples.formula(source=aligned))

        content = Page.content(html)
        assert "/web-assets/content.css" in Page.head(html)
        assert 'class="cms-latex" data-display="true"' in content
        assert '<span class="cms-math cms-math-display" data-latex=' in content
        assert "<mtable" in content

    async def test_the_source_fallback_keeps_the_same_wrapper_classes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                html = await Cms.reading_page(
                    shell,
                    client,
                    Samples.formula(source=r"\overleftarrow{a + b}"),
                )

        content = Page.content(html)
        assert "/web-assets/content.css" in Page.head(html)
        assert 'class="cms-latex" data-display="true"' in content
        # The same scroll box and the same display flag as a converted formula.
        assert 'class="cms-math cms-math--source cms-math-display"' in content
        assert "$$\\overleftarrow{a + b}$$" in content


class TestOtherProjections:
    """The feed and the text projections are not the reading page."""

    def test_the_feed_projection_keeps_the_server_html_without_scripts(self) -> None:
        blocks = BlockList(
            root=(
                LatexBlock(id="x1", content=Samples.text(FORMULA), display=True),
                MermaidBlock(id="g1", content=Samples.text(DIAGRAM)),
                CodeBlock(id="c1", language="python", content=Samples.text("def f(): pass")),
            )
        )

        html = str(BlockRenderer().render_blocks(blocks))

        assert "<math" in html
        assert "data-mermaid-source" in html
        assert "<script" not in html
        assert "<svg" not in html

    def test_markdown_and_text_keep_the_authored_source(self) -> None:
        blocks = BlockList(
            root=(
                LatexBlock(id="x1", content=Samples.text(FORMULA)),
                MermaidBlock(id="g1", content=Samples.text(DIAGRAM)),
                LatexBlock(id="x2", content=Samples.text("E = mc^2"), display=True),
            )
        )

        markdown = BlockTextRenderer.markdown(blocks)
        text = BlockTextRenderer.text(blocks)

        assert f"${FORMULA}$" in markdown
        assert "```mermaid" in markdown
        assert DIAGRAM in markdown
        assert "$$\nE = mc^2\n$$" in markdown
        assert FORMULA in text
        assert DIAGRAM in text


class TestLexerTable:
    """The highlight table is explicit: no language is guessed at."""

    def test_only_known_languages_are_highlighted(self) -> None:
        assert CodeHighlighter.supports("python")
        assert CodeHighlighter.supports("PYTHON")
        assert CodeHighlighter.supports("py")
        assert CodeHighlighter.supports("tsx")
        assert not CodeHighlighter.supports("brainfuck")
        assert not CodeHighlighter.supports("markdown")
        assert not CodeHighlighter.supports(None)

    def test_unsupported_languages_are_escaped_and_left_alone(self) -> None:
        rendered = CodeHighlighter().highlight("brainfuck", "<b> + ++")

        assert rendered == "&lt;b&gt; + ++"
        assert "tok-" not in rendered


class TestPackaging:
    """The vendored tree must reach an installed package, not just this checkout."""

    def test_every_vendored_file_is_declared_as_package_data(self) -> None:
        project = Path(__file__).resolve().parent.parent
        config = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = config["tool"]["setuptools"]["package-data"]["rhosocial.cms.adapters.web"]

        vendored = [
            f"static/{path.relative_to(STATIC).as_posix()}"
            for path in VENDOR.rglob("*")
            if path.is_file()
        ]
        assert len(vendored) > 250
        uncovered = sorted(
            name
            for name in vendored
            if not any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)
        )
        assert not uncovered
