"""Integrated RIAO+RINAP Text-Fabric build and M6 invariant report.

M0--M5 deliberately keep source interpretation in small independently tested
modules. M6 is the first place where those views are joined into an actual
Text-Fabric graph. ``sign`` is the TF slot type.

Text-Fabric requires every non-slot warp node to map to at least one slot.
ORACC legitimately contains textual entities with no semantic sign extent.
Following the accepted project-family architecture, those textual positions
remain inside TF through explicit synthetic empty ``sign`` slots. Synthetic
slots are technical positional anchors, never fabricated cuneiform signs.
Semantic/source sign cardinality is therefore tracked separately from total TF
slot cardinality.
"""

from __future__ import annotations

import json
import shutil
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from tf.fabric import Fabric

from . import (
    TF_VERSION,
    alphabetic,
    feature_descriptions,
    lexemes,
    loader,
    metadata,
    paths,
    sections,
    slotplan,
    translations,
    words,
)


# Legacy reader contract. Current builds do not emit a zero-span sidecar;
# these names remain public so older artifacts can still be inspected.
ZERO_SPAN_SCHEMA = "oracc-tf-zero-span-v1"
ZERO_SPAN_FILENAME = "zero-span.json"
ZERO_SPAN_REASON = (
    "Legacy ORACC-TF zero-span sidecar retained for reading older artifacts; "
    "current textual zero-span entities use explicit synthetic TF slots."
)
TRANSLATION_GAP_SCHEMA = "oracc-tf-translation-gaps-v1"
TRANSLATION_GAP_FILENAME = "translation-gaps.json"


# Text-Fabric resolves every feature referenced by an otext format while it
# initializes the T API. Sparse fixtures and real source subsets can have no
# values at all for an optional display feature, but the feature itself must
# still exist if the format advertises it.
_FORMAT_DEPENDENCY_FEATURES = (
    "utf8",
    "cuneiform_trailer",
    "form",
    "cf",
    "gw",
)


class CorpusBuildError(RuntimeError):
    """The joined TF graph cannot be built without violating source invariants."""


@dataclass(frozen=True)
class CorpusBuildReport:
    """Measurements made while producing one joined TF dataset."""

    documents: int
    populated_documents: int
    stub_documents: int
    unique_document_keys: int
    document_key_collisions: int
    words: int
    signs: int
    synthetic_slots: int
    tf_slots: int
    unicode_signs: int
    slotless_words: int
    lines: int
    lexemes: int
    sign_word_membership_errors: int
    word_line_membership_errors: int
    section_path_errors: int
    tf_node_counts: dict[str, int]
    zero_span_counts: dict[str, int]
    translation_units: int = 0
    translation_gaps: int = 0
    translation_gap_details: tuple[str, ...] = ()
    source_members: int | None = None
    readable_source_members: int | None = None
    unreadable_source_members: int | None = None
    source_hazards: tuple[loader.SourceHazard, ...] | None = None

    @property
    def semantic_signs(self) -> int:
        """Explicit name for the backwards-compatible ``signs`` measurement."""
        return self.signs

    @property
    def unicode_coverage(self) -> float:
        return self.unicode_signs / self.signs if self.signs else 0.0

    @property
    def tf_documents(self) -> int:
        return self.tf_node_counts.get("document", 0)

    @property
    def tf_words(self) -> int:
        return self.tf_node_counts.get("word", 0)

    @property
    def tf_lines(self) -> int:
        return self.tf_node_counts.get("line", 0)

    @property
    def tf_lexemes(self) -> int:
        return self.tf_node_counts.get("lex", 0)

    @property
    def zero_span_nodes(self) -> int:
        return sum(self.zero_span_counts.values())

    @property
    def zero_span_documents(self) -> int:
        return self.zero_span_counts.get("document", 0)

    @property
    def zero_span_words(self) -> int:
        return self.zero_span_counts.get("word", 0)

    def report(self) -> str:
        tf_counts = ", ".join(
            f"{otype}={count}" for otype, count in sorted(self.tf_node_counts.items())
        )
        zero_counts = ", ".join(
            f"{otype}={count}" for otype, count in sorted(self.zero_span_counts.items())
        ) or "none"
        lines: list[str] = []
        if self.source_members is not None:
            if self.readable_source_members is None or self.unreadable_source_members is None:
                raise CorpusBuildError("source-member report is only partially measured")
            lines.extend((
                f"source members             : {self.source_members:>8,}",
                f"readable source members    : {self.readable_source_members:>8,}",
                f"unreadable source members  : {self.unreadable_source_members:>8,}",
            ))
        lines.extend((
            f"documents                  : {self.documents:>8,}",
            f"populated documents        : {self.populated_documents:>8,}",
            f"stub documents             : {self.stub_documents:>8,}",
            f"unique document keys       : {self.unique_document_keys:>8,}",
            f"document key collisions    : {self.document_key_collisions:>8,}",
            f"words                      : {self.words:>8,}",
            f"semantic/source signs      : {self.signs:>8,}",
            f"synthetic empty slots      : {self.synthetic_slots:>8,}",
            f"total TF slots             : {self.tf_slots:>8,}",
            f"unicode signs              : {self.unicode_signs:>8,} ({self.unicode_coverage:.4%})",
            f"slotless source words      : {self.slotless_words:>8,}",
            f"lines                      : {self.lines:>8,}",
            f"lexemes                    : {self.lexemes:>8,}",
            f"translation units          : {self.translation_units:>8,}",
            f"unaligned translation gaps : {self.translation_gaps:>8,}",
            f"sign→word errors           : {self.sign_word_membership_errors:>8,}",
            f"word→line errors           : {self.word_line_membership_errors:>8,}",
            f"section path errors        : {self.section_path_errors:>8,}",
            f"TF node counts             : {tf_counts}",
            f"unanchored node counts     : {zero_counts}",
        ))
        return "\n".join(lines)


@dataclass(frozen=True)
class _MaterialisedGraph:
    node_features: dict[str, dict[int, str | int]]
    edge_features: dict[str, dict[int, set[int]]]
    meta_data: dict[str, dict[str, object]]
    tf_node_counts: dict[str, int]
    zero_span_counts: dict[str, int]


class _Graph:
    """Provisional graph remapped to Text-Fabric node intervals at save time."""

    TYPE_ORDER = (
        "document",
        "face",
        "column",
        "line",
        "chunk",
        "phrase",
        "word",
        "lex",
        "translation_unit",
        "translation_note",
    )

    def __init__(self, *, dataset_title: str = "ORACC-TF RIAO + RINAP") -> None:
        self.dataset_title = dataset_title
        self.next_non_slot = 1
        self.non_slot_otype: dict[int, str] = {}
        self.non_slot_oslots: dict[int, set[int]] = {}
        self.slot_features: dict[str, dict[int, str | int]] = defaultdict(dict)
        self.node_features: dict[str, dict[int, str | int]] = defaultdict(dict)
        self.edges: dict[str, dict[int, set[int]]] = defaultdict(dict)

    def node(self, otype: str, oslots: Iterable[int] = ()) -> int:
        node = self.next_non_slot
        self.next_non_slot += 1
        self.non_slot_otype[node] = otype
        self.non_slot_oslots[node] = set(oslots)
        return node

    def feature(self, node: int, **features: object) -> None:
        for name, value in features.items():
            if value is None:
                continue
            if isinstance(value, bool):
                value = int(value)
            if not isinstance(value, (str, int)):
                value = _json(value)
            self.node_features[name][node] = value

    def slot_feature(self, slot: int, **features: object) -> None:
        for name, value in features.items():
            if value is None:
                continue
            if isinstance(value, bool):
                value = int(value)
            if not isinstance(value, (str, int)):
                value = _json(value)
            self.slot_features[name][slot] = value

    def edge(self, name: str, source: int, target: int) -> None:
        self.edges[name].setdefault(source, set()).add(target)

    def add_oslots(self, node: int, slots: Iterable[int]) -> None:
        self.non_slot_oslots[node].update(slots)

    def _node_remap(self, max_slot: int, included: set[int]) -> dict[int, int]:
        """Put every included non-slot otype in one contiguous TF interval."""
        groups: dict[str, list[int]] = defaultdict(list)
        for node, otype in self.non_slot_otype.items():
            if node in included:
                groups[otype].append(node)

        ordered_types = [otype for otype in self.TYPE_ORDER if otype in groups]
        ordered_types.extend(sorted(set(groups) - set(ordered_types)))

        remap: dict[int, int] = {}
        actual = max_slot + 1
        for otype in ordered_types:
            for provisional in groups[otype]:
                remap[provisional] = actual
                actual += 1
        return remap

    def materialise(self, max_slot: int) -> _MaterialisedGraph:
        all_nodes = set(self.non_slot_otype)
        omitted = {node for node in all_nodes if not self.non_slot_oslots.get(node)}
        zero_counts = Counter(self.non_slot_otype[node] for node in omitted)
        if omitted:
            detail = ", ".join(
                f"{otype}={count}" for otype, count in sorted(zero_counts.items())
            )
            raise CorpusBuildError(
                "empty-slot planning left unanchored TF nodes; classify them "
                f"explicitly instead of falling back to a sidecar: {detail}"
            )

        included = all_nodes
        remap = self._node_remap(max_slot, included)
        tf_counts = Counter(self.non_slot_otype[node] for node in included)
        tf_counts["sign"] = max_slot

        otype: dict[int, str] = {slot: "sign" for slot in range(1, max_slot + 1)}
        otype.update({remap[node]: self.non_slot_otype[node] for node in included})

        node_features: dict[str, dict[int, str | int]] = {"otype": otype}
        all_names = set(self.slot_features) | set(self.node_features)
        if "ugaritic" not in all_names:
            all_names.discard("unicode_display")
        for name in all_names:
            data: dict[int, str | int] = {}
            data.update(self.slot_features.get(name, {}))
            data.update({
                remap[node]: value
                for node, value in self.node_features.get(name, {}).items()
                if node in included
            })
            if data:
                node_features[name] = data

        # Keep the declared text formats loadable for sparse corpora.  An empty
        # mapping emits a valid feature file without inventing source values.
        for name in _FORMAT_DEPENDENCY_FEATURES:
            node_features.setdefault(name, {})

        edge_features: dict[str, dict[int, set[int]]] = {
            "oslots": {
                remap[node]: set(self.non_slot_oslots[node])
                for node in included
            }
        }
        for name, data in self.edges.items():
            tf_data: dict[int, set[int]] = {}
            for source, targets in data.items():
                if source not in included:
                    raise CorpusBuildError(
                        f"edge feature {name!r} has unanchored source node {source}"
                    )
                missing = set(targets) - included
                if missing:
                    raise CorpusBuildError(
                        f"edge feature {name!r} targets unanchored nodes {sorted(missing)[:5]!r}"
                    )
                if targets:
                    tf_data[remap[source]] = {remap[target] for target in targets}
            if tf_data:
                edge_features[name] = tf_data

        section_levels = [
            otype for otype in ("document", "face", "line")
            if tf_counts.get(otype, 0)
        ]
        section_spec = ",".join(section_levels)

        meta_data: dict[str, dict[str, object]] = {
            "": {
                "name": self.dataset_title,
                "converter": "oracc-tf",
                "version": TF_VERSION,
            },
            "otext": {
                "sectionTypes": section_spec,
                "sectionFeatures": section_spec,
                "fmt:text-orig-full": "sign#{utf8}{cuneiform_trailer}",
                "fmt:text-trans-full": "word#{form} ",
                "fmt:lex-default": "lex#{cf} [{gw}]",
            },
            "otype": {
                "valueType": "str",
                "description": feature_descriptions.require("otype"),
            },
            "oslots": {
                "valueType": "str",
                "description": feature_descriptions.require("oslots"),
            },
        }
        if "ugaritic" in node_features:
            formats = meta_data["otext"]
            formats["fmt:text-source-full"] = formats["fmt:text-orig-full"]
            formats["fmt:text-orig-full"] = "word#{unicode_display}"
            formats["fmt:text-orig-unicode"] = "word#{unicode_display}"
        int_features = {"catalogue_present", "lemmaknown", "populated", "synthetic", "translation_rows"}
        for name in set(node_features) - {"otype"}:
            meta_data[name] = {
                "valueType": "int" if name in int_features else "str",
                "description": feature_descriptions.require(name),
            }
        for name in set(edge_features) - {"oslots"}:
            meta_data[name] = {
                "valueType": "str",
                "description": feature_descriptions.require(name),
            }

        return _MaterialisedGraph(
            node_features=node_features,
            edge_features=edge_features,
            meta_data=meta_data,
            tf_node_counts=dict(sorted(tf_counts.items())),
            zero_span_counts={},
        )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _source_gdl(word: words.WordRecord) -> str | None:
    if "gdl" not in word.features:
        return None
    return _json(word.features["gdl"])


def _native_source_markers_json(doc: dict) -> str:
    """Retain nonlexical CDL events and their exact source-array paths.

    This opt-in archival feature avoids inventing TF word/sign/line nodes.
    Paths are indexes in nested source `cdl` arrays, not inferred IDs.
    """
    markers: list[dict[str, object]] = []
    stack: list[tuple[dict, list[int]]] = [(doc, [])]
    while stack:
        entry, path = stack.pop()
        if entry.get("node") == "d":
            markers.append({"path": path, "marker": entry})
        children = entry.get("cdl") or []
        if not isinstance(children, list):
            raise CorpusBuildError(f"source CDL children are not an array at {path}")
        for index in range(len(children) - 1, -1, -1):
            child = children[index]
            if not isinstance(child, dict):
                raise CorpusBuildError(f"source CDL child is not an object at {path + [index]}")
            stack.append((child, path + [index]))
    return _json(markers)


def _catalogue_feature_value(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return _json(value)


_CATALOGUE_FEATURES = (
    "designation",
    "genre",
    "subgenre",
    "period",
    "provenience",
    "language",
    "supergenre",
    "ruler",
    "object_type",
    "material",
    "script",
    "exemplars",
    "primary_publication",
    "pleiades_id",
    "pleiades_coord",
    "cdli_id",
    "collection",
)


def _add_section_features(
    graph: _Graph,
    node: int,
    source: sections.SectionNode,
    *,
    document_key: str,
) -> None:
    graph.feature(
        node,
        source_id=source.source_id,
        document_key=document_key,
        label=source.label,
        ref=source.ref,
        synthetic=source.synthetic,
        chunk_type=source.chunk_type,
        chunk_subtype=source.chunk_subtype,
        implicit=source.implicit,
    )


def _normalize_tf_generated_metadata(out_dir: Path) -> None:
    """Remove Text-Fabric's volatile writer timestamp from publishable bytes.

    ``Fabric.save()`` injects ``@dateWritten=<wall clock>`` into every feature
    file. That metadata is generated by Text-Fabric rather than derived from
    ORACC source state, and it makes otherwise identical rebuilds hash
    differently. P-005 provenance lives in the distribution manifest, so the
    generated timestamp is removed instead of replaced by a fabricated time.
    Only the metadata header before the first blank line is touched.
    """
    for path in sorted(out_dir.glob("*.tf")):
        if not path.is_file():
            continue
        temp = path.with_name(f".{path.name}.normalize")
        try:
            payload = path.read_bytes()
            header, separator, body = payload.partition(b"\n\n")
            if not separator:
                raise CorpusBuildError(
                    f"Text-Fabric feature lacks a metadata/body separator: {path}"
                )
            lines = header.split(b"\n")
            normalized = b"\n".join(
                line for line in lines if not line.startswith(b"@dateWritten=")
            )
            if normalized != header:
                temp.write_bytes(normalized + separator + body)
                temp.replace(path)
        except OSError as exc:
            raise CorpusBuildError(
                f"cannot normalize Text-Fabric generated metadata in {path}: {exc}"
            ) from exc
        finally:
            temp.unlink(missing_ok=True)


def _clean_replaced_artifact(out_dir: Path, materialised: _MaterialisedGraph) -> None:
    """Remove files from the previous TF artifact after a successful save.

    ``Fabric.save()`` overwrites features it is given but leaves unrelated
    ``*.tf`` files and binary caches in place. Cleanup must happen only after
    save succeeds so a rejected rebuild does not proactively destroy the last
    valid artifact.
    """
    expected = set(materialised.node_features) | set(materialised.edge_features)
    expected.update(
        name
        for name in materialised.meta_data
        if name and name not in materialised.node_features and name not in materialised.edge_features
    )
    try:
        for path in out_dir.glob("*.tf"):
            if path.is_file() and path.stem not in expected:
                path.unlink()
        cache = out_dir / ".tf"
        if cache.exists():
            shutil.rmtree(cache)
        (out_dir / ZERO_SPAN_FILENAME).unlink(missing_ok=True)
        (out_dir / TRANSLATION_GAP_FILENAME).unlink(missing_ok=True)
    except OSError as exc:
        raise CorpusBuildError(
            f"cannot clean stale Text-Fabric artifact in {out_dir}: {exc}"
        ) from exc


def _write_translation_gap_inventory(
    out_dir: Path, gaps: list[dict[str, object]]
) -> None:
    """Persist source identities and reasons for translation units omitted by alignment."""
    category_counts = Counter(str(gap["reason"]) for gap in gaps)
    payload = {
        "schema": TRANSLATION_GAP_SCHEMA,
        "count": len(gaps),
        "category_counts": dict(sorted(category_counts.items())),
        "gaps": gaps,
    }
    path = out_dir / TRANSLATION_GAP_FILENAME
    temp = path.with_name(f".{path.name}.tmp")
    try:
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temp.replace(path)
    except OSError as exc:
        raise CorpusBuildError(
            f"cannot write translation gap inventory {path}: {exc}"
        ) from exc
    finally:
        temp.unlink(missing_ok=True)


def load_zero_span(out_dir: Path | str) -> dict[str, object]:
    """Load and minimally validate a legacy deterministic zero-span sidecar."""
    path = Path(out_dir) / ZERO_SPAN_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CorpusBuildError(f"cannot read zero-span sidecar {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != ZERO_SPAN_SCHEMA:
        raise CorpusBuildError(f"unsupported zero-span sidecar schema in {path}")
    if not isinstance(data.get("nodes"), list) or not isinstance(data.get("edges"), list):
        raise CorpusBuildError(f"invalid zero-span sidecar structure in {path}")
    return data


def build_tf(
    out_dir: Path | str,
    *,
    editions: Iterable[loader.Edition],
    metadata_index: metadata.MetadataIndex,
    translations_by_document: dict[str, Iterable[object]] | None = None,
    dataset_title: str = "ORACC-TF RIAO + RINAP",
    preserve_source_word: bool = False,
    preserve_source_document: bool = False,
    preserve_source_markers: bool = False,
) -> CorpusBuildReport:
    """Build one joined TF dataset with explicit empty positional anchors."""
    if not isinstance(dataset_title, str) or not dataset_title.strip():
        raise CorpusBuildError("dataset_title must be a nonempty string")
    if not isinstance(preserve_source_word, bool):
        raise CorpusBuildError("preserve_source_word must be bool")
    if not isinstance(preserve_source_document, bool):
        raise CorpusBuildError("preserve_source_document must be bool")
    if not isinstance(preserve_source_markers, bool):
        raise CorpusBuildError("preserve_source_markers must be bool")
    graph = _Graph(dataset_title=dataset_title)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    next_semantic_slot = 1
    next_tf_slot = 1
    synthetic_slots = 0
    document_count = 0
    populated_count = 0
    stub_count = 0
    word_count = 0
    slotless_words = 0
    unicode_signs = 0
    line_count = 0
    word_line_errors = 0
    section_path_errors = 0
    key_counts: Counter[str] = Counter()
    sign_word_memberships: Counter[int] = Counter()
    lex_nodes: dict[lexemes.LexemeKey, int] = {}
    translation_count = 0
    translation_gap_count = 0
    translation_gap_details: list[str] = []
    translation_gap_inventory: list[dict[str, object]] = []
    translations_by_document = translations_by_document or {}
    seen_translation_documents: set[str] = set()

    for edition in editions:
        document_count += 1
        key_counts[edition.key] += 1
        if edition.populated:
            populated_count += 1
        else:
            stub_count += 1

        section_view = sections.walk_document(edition.doc)
        source_words = list(
            words.iter_words(edition.doc, start_slot=next_semantic_slot)
        )
        if len(source_words) != edition.word_count:
            raise CorpusBuildError(
                f"{edition.key}: loader says {edition.word_count} words "
                f"but M2 yielded {len(source_words)}"
            )

        by_word = {word.source_id: word for word in source_words}
        if len(by_word) != len(source_words):
            raise CorpusBuildError(f"{edition.key}: duplicate source word ids")

        for word in source_words:
            if not word.signs:
                slotless_words += 1
            for semantic_slot, sign in zip(word.slot_ids, word.signs, strict=True):
                sign_word_memberships[semantic_slot] += 1
                utf8 = sign.value.get("utf8")
                if isinstance(utf8, str) and utf8:
                    unicode_signs += 1
            next_semantic_slot = word.slot_end

        try:
            slot_plan = slotplan.build_slot_plan(
                text_id=edition.text_id,
                source_words=source_words,
                section_view=section_view,
                start_tf_slot=next_tf_slot,
            )
        except slotplan.SlotPlanError as exc:
            raise CorpusBuildError(f"{edition.key}: {exc}") from exc
        synthetic_slots += slot_plan.synthetic_slots
        next_tf_slot = slot_plan.next_tf_slot

        for event in slot_plan.events:
            if event.synthetic:
                graph.slot_feature(
                    event.slot,
                    document_key=edition.key,
                    source_id=event.source_id,
                    word_id=event.word_id,
                    synthetic=1,
                )
                continue
            sign = event.sign
            if sign is None or event.word_id is None:
                raise CorpusBuildError(
                    f"{edition.key}: semantic TF slot {event.slot} lacks source sign ownership"
                )
            utf8 = sign.value.get("utf8")
            source_word = by_word[event.word_id]
            is_final_semantic_sign = event.semantic_slot == source_word.slot_ids[-1]
            graph.slot_feature(
                event.slot,
                document_key=edition.key,
                word_id=event.word_id,
                src_path=sign.src_path,
                utf8=utf8 if isinstance(utf8, str) else None,
                readingu=utf8 if isinstance(utf8, str) else None,
                cuneiform_trailer=" " if is_final_semantic_sign else None,
                sign_json=_json(sign.value),
                gdl_id=sign.value.get("id"),
                gdl_form=sign.value.get("form"),
                gdl_sexified=sign.value.get("sexified"),
            )

        joined = metadata.join_edition(edition, metadata_index)
        document_node = graph.node("document", slot_plan.document_slots)
        graph.feature(
            document_node,
            document=edition.key,
            document_key=edition.key,
            source_id=edition.text_id,
            text_id=edition.text_id,
            subproject=edition.subproject,
            populated=int(edition.populated),
            catalogue_present=int(joined.catalogue_present),
            catalogue_json=_json(joined.catalogue),
            license=joined.license,
            license_url=joined.license_url,
            license_type=joined.license_type,
        )
        if preserve_source_document:
            # Opt-in exact source header, never a claim that Nino or ORACC
            # licence metadata alone settles edited-works reuse rights.
            from hashlib import sha256
            graph.feature(
                document_node,
                document_meta_json=_json({
                    key: value for key, value in edition.doc.items() if key != "cdl"
                }),
                source_sha256=sha256(edition.path.read_bytes()).hexdigest(),
            )
        if preserve_source_markers:
            graph.feature(
                document_node,
                source_markers_json=_native_source_markers_json(edition.doc),
            )
        for name in _CATALOGUE_FEATURES:
            graph.feature(
                document_node,
                **{name: _catalogue_feature_value(joined.catalogue.get(name))},
            )

        face_nodes: dict[str, int] = {}
        column_nodes: dict[str, int] = {}
        line_nodes: dict[str, int] = {}
        line_sources = {line.source_id: line for line in section_view.lines}
        line_slot_map = {line.source_id: slot_plan.section_slots[line] for line in section_view.lines}

        for face in section_view.faces:
            if face.source_id in face_nodes:
                raise CorpusBuildError(f"{edition.key}: duplicate face id {face.source_id!r}")
            node = graph.node("face", slot_plan.section_slots[face])
            face_nodes[face.source_id] = node
            _add_section_features(graph, node, face, document_key=edition.key)
            graph.feature(node, face=face.source_id)
            graph.edge("face_document", node, document_node)

        for column in section_view.columns:
            if column.source_id in column_nodes:
                raise CorpusBuildError(
                    f"{edition.key}: duplicate column id {column.source_id!r}"
                )
            node = graph.node("column", slot_plan.section_slots[column])
            column_nodes[column.source_id] = node
            _add_section_features(graph, node, column, document_key=edition.key)
            graph.feature(node, column_id=column.source_id)
            if column.face_id is None or column.face_id not in face_nodes:
                if edition.populated:
                    section_path_errors += 1
            else:
                graph.edge("column_face", node, face_nodes[column.face_id])

        for line in section_view.lines:
            line_count += 1
            if line.source_id in line_nodes:
                raise CorpusBuildError(f"{edition.key}: duplicate line id {line.source_id!r}")
            node = graph.node("line", slot_plan.section_slots[line])
            line_nodes[line.source_id] = node
            _add_section_features(graph, node, line, document_key=edition.key)
            graph.feature(node, line=line.source_id, lnno=line.label)

            if line.face_id is None or line.face_id not in face_nodes:
                if edition.populated:
                    section_path_errors += 1
            else:
                graph.edge("line_face", node, face_nodes[line.face_id])
            if line.column_id is not None:
                if line.column_id not in column_nodes:
                    if edition.populated:
                        section_path_errors += 1
                else:
                    graph.edge("line_column", node, column_nodes[line.column_id])

        for chunk in section_view.chunks:
            node = graph.node("chunk", slot_plan.section_slots[chunk])
            _add_section_features(graph, node, chunk, document_key=edition.key)

        for phrase in section_view.phrases:
            node = graph.node("phrase", slot_plan.section_slots[phrase])
            _add_section_features(graph, node, phrase, document_key=edition.key)

        section_words = section_view.word_to_line
        word_line_errors += len(set(section_words) ^ set(by_word))

        for word in source_words:
            word_count += 1
            slots = set(slot_plan.word_slots[word.source_id])
            word_node = graph.node("word", slots)
            graph.feature(
                word_node,
                source_id=word.source_id,
                document_key=edition.key,
                ref=word.ref,
                frag=word.frag,
                form=word.form,
                lang=word.lang,
                cf=word.cf,
                gw=word.gw,
                sense=word.sense,
                norm=word.norm,
                pos=word.pos,
                epos=word.epos,
                inst=word.inst,
                sig=word.sig,
                lemmaknown=word.lemmaknown,
                gdl_json=_source_gdl(word),
            )
            if (word.lang or "").endswith("-040"):
                reading = alphabetic.render(word.frag or word.form or "")
                graph.feature(word_node, ugaritic=reading, unicode_display=reading + " ")
            elif word.signs:
                # Match the sign format even in mixed-language lines.
                glyphs = "".join(s.value["utf8"] for s in word.signs
                                 if isinstance(s.value.get("utf8"), str))
                graph.feature(word_node, unicode_display=glyphs + " ")
            if preserve_source_word:
                # Opt-in lossless ORACC record; never changes released 1.0 defaults.
                graph.feature(word_node, word_json=_json(word.source))

            line_id = section_words.get(word.source_id)
            if line_id is not None and line_id in line_nodes:
                graph.edge("word_line", word_node, line_nodes[line_id])
                line_source = line_sources[line_id]
                if line_source.face_id not in face_nodes and edition.populated:
                    section_path_errors += 1
            elif edition.populated:
                section_path_errors += 1

            for key in lexemes.keys_for_word(word):
                lex_node = lex_nodes.get(key)
                if lex_node is None:
                    lex_node = graph.node("lex")
                    lex_nodes[key] = lex_node
                    graph.feature(
                        lex_node,
                        lexeme=_json([key.lang, key.cf, key.gw, key.pos]),
                        lang=key.lang,
                        cf=key.cf,
                        gw=key.gw,
                        pos=key.pos,
                    )
                graph.add_oslots(lex_node, slots)
                graph.edge("word_lex", word_node, lex_node)

        translation_units = tuple(translations_by_document.get(edition.key, ()))
        if translation_units:
            seen_translation_documents.add(edition.key)
        line_ids = [line.source_id for line in section_view.lines]
        line_positions: dict[str, int] = {}
        for position, source_id in enumerate(line_ids):
            if source_id in line_positions:
                raise CorpusBuildError(f"{edition.key}: duplicate source line id {source_id!r}")
            line_positions[source_id] = position
        for ordinal, unit in enumerate(translation_units, start=1):
            sref = getattr(unit, "sref", None)
            eref = getattr(unit, "eref", None)
            if sref is None and eref is None:
                translation_gap_count += 1
                source_id = getattr(unit, "source_id", None)
                subtype = getattr(unit, "subtype", None) or "unspecified"
                generated_id = source_id or f"{edition.text_id}.tr{ordinal}"
                translation_gap_inventory.append({
                    "document_key": edition.key,
                    "translation_id": f"{edition.key}:{generated_id}",
                    "translation_source_id": source_id,
                    "subtype": getattr(unit, "subtype", None),
                    "reason": "missing-source-range",
                    "sref": sref,
                    "eref": eref,
                    "rows": getattr(unit, "rows", None),
                    "source_sha256": getattr(unit, "source_sha256", None),
                })
                translation_gap_details.append(
                    f"{edition.key}:{generated_id}:subtype={subtype}:source provides no line range"
                )
                continue
            if not isinstance(sref, str) or not isinstance(eref, str):
                raise CorpusBuildError(f"{edition.key}: translation unit has invalid line range")
            if sref not in line_positions or eref not in line_positions:
                translation_gap_count += 1
                source_id = getattr(unit, "source_id", None)
                subtype = getattr(unit, "subtype", None) or "unspecified"
                generated_id = source_id or f"{edition.text_id}.tr{ordinal}"
                translation_gap_inventory.append({
                    "document_key": edition.key,
                    "translation_id": f"{edition.key}:{generated_id}",
                    "translation_source_id": source_id,
                    "subtype": getattr(unit, "subtype", None),
                    "reason": "unresolved-source-range",
                    "sref": sref,
                    "eref": eref,
                    "rows": getattr(unit, "rows", None),
                    "source_sha256": getattr(unit, "source_sha256", None),
                })
                translation_gap_details.append(
                    f"{edition.key}:{generated_id}:subtype={subtype}:unresolved source line range {sref}..{eref}"
                )
                continue
            start, end = line_positions[sref], line_positions[eref]
            if end < start:
                raise CorpusBuildError(
                    f"{edition.key}: translation range is reversed: {sref!r}..{eref!r}"
                )
            span_ids = line_ids[start : end + 1]
            slots = tuple(sorted({slot for source_id in span_ids for slot in line_slot_map[source_id]}))
            if not slots:
                raise CorpusBuildError(
                    f"{edition.key}: translation range {sref!r}..{eref!r} has no TF slots"
                )
            source_id = getattr(unit, "source_id", None)
            generated_id = source_id or f"{edition.text_id}.tr{ordinal}"
            translation_id = f"{edition.key}:{generated_id}"
            unit_node = graph.node("translation_unit", slots)
            graph.feature(
                unit_node,
                translation_id=translation_id,
                translation_source_id=source_id,
                translation_sref=sref,
                translation_eref=eref,
                translation_rows=getattr(unit, "rows", None),
                translation_subtype=getattr(unit, "subtype", None),
                translation_label=getattr(unit, "label", None),
                translation_se_label=getattr(unit, "se_label", None),
                translation_text=getattr(unit, "text", None),
                translation_text_raw=getattr(unit, "text_raw", None),
                translation_source_name=getattr(unit, "source_name", None),
                translation_source_sha256=getattr(unit, "source_sha256", None),
                translation_source_url=getattr(unit, "source_url", None),
                translation_source_license=getattr(unit, "source_license", None),
                translation_source_license_url=getattr(unit, "source_license_url", None),
                document_key=edition.key,
            )
            graph.edge("translation_document", unit_node, document_node)
            for source_id in span_ids:
                graph.edge("translation_line", unit_node, line_nodes[source_id])
            translation_count += 1
            for note_ordinal, note_text in enumerate(getattr(unit, "notes", ()) or (), start=1):
                if not isinstance(note_text, str) or not note_text:
                    continue
                note_node = graph.node("translation_note", slots)
                graph.feature(
                    note_node,
                    translation_note_id=f"{translation_id}.note{note_ordinal}",
                    translation_note_text=note_text,
                    document_key=edition.key,
                )
                graph.edge("translation_note_unit", note_node, unit_node)

    semantic_signs = next_semantic_slot - 1
    max_tf_slot = next_tf_slot - 1
    collision_count = sum(count - 1 for count in key_counts.values() if count > 1)
    membership_errors = (
        sum(count != 1 for count in sign_word_memberships.values())
        + semantic_signs
        - len(sign_word_memberships)
    )

    if collision_count:
        raise CorpusBuildError(
            f"qualified document keys are not unique: {collision_count} collisions"
        )
    if document_count == 0 or max_tf_slot == 0:
        raise CorpusBuildError("cannot emit a Text-Fabric corpus with no documents")
    unknown_translation_documents = set(translations_by_document) - seen_translation_documents
    for key in sorted(unknown_translation_documents):
        units = tuple(translations_by_document[key])
        translation_gap_count += len(units)
        for i, unit in enumerate(units, start=1):
            source_id = getattr(unit, "source_id", None)
            generated_id = source_id or f"unit-{i}"
            subtype = getattr(unit, "subtype", None) or "unspecified"
            translation_gap_inventory.append({
                "document_key": key,
                "translation_id": f"{key}:{generated_id}",
                "translation_source_id": source_id,
                "subtype": getattr(unit, "subtype", None),
                "reason": "document-not-in-corpus",
                "sref": getattr(unit, "sref", None),
                "eref": getattr(unit, "eref", None),
                "rows": getattr(unit, "rows", None),
                "source_sha256": getattr(unit, "source_sha256", None),
            })
            translation_gap_details.append(
                f"{key}:{generated_id}:subtype={subtype}:document absent from corpus build"
            )

    materialised = graph.materialise(max_tf_slot)
    tf = Fabric(locations=str(out_dir), silent="deep")
    if not tf.save(
        nodeFeatures=materialised.node_features,
        edgeFeatures=materialised.edge_features,
        metaData=materialised.meta_data,
        silent="deep",
    ):
        raise CorpusBuildError(f"Text-Fabric rejected generated graph in {out_dir}")

    _clean_replaced_artifact(out_dir, materialised)
    _write_translation_gap_inventory(out_dir, translation_gap_inventory)
    _normalize_tf_generated_metadata(out_dir)

    return CorpusBuildReport(
        documents=document_count,
        populated_documents=populated_count,
        stub_documents=stub_count,
        unique_document_keys=len(key_counts),
        document_key_collisions=collision_count,
        words=word_count,
        signs=semantic_signs,
        synthetic_slots=synthetic_slots,
        tf_slots=max_tf_slot,
        unicode_signs=unicode_signs,
        slotless_words=slotless_words,
        lines=line_count,
        lexemes=len(lex_nodes),
        sign_word_membership_errors=membership_errors,
        word_line_membership_errors=word_line_errors,
        section_path_errors=section_path_errors,
        tf_node_counts=materialised.tf_node_counts,
        zero_span_counts=materialised.zero_span_counts,
        translation_units=translation_count,
        translation_gaps=translation_gap_count,
        translation_gap_details=tuple(translation_gap_details),
    )


def build_full_tf(
    out_dir: Path | str,
    *,
    data: Path = paths.DATA,
    translations_by_document: dict[str, Iterable[object]] | None = None,
) -> CorpusBuildReport:
    """Build the complete parseable RIAO+RINAP corpus with omission accounting."""
    data = Path(data)
    metadata_index = metadata.load_index(data)
    source_members = 0
    readable_source_members = 0
    hazards: list[loader.SourceHazard] = []

    def editions() -> Iterable[loader.Edition]:
        nonlocal source_members, readable_source_members
        for observation in loader.iter_source_observations(data):
            source_members += 1
            if isinstance(observation, loader.SourceHazard):
                hazards.append(observation)
                continue
            readable_source_members += 1
            yield observation.edition

    report = build_tf(
        out_dir,
        editions=editions(),
        metadata_index=metadata_index,
        translations_by_document=translations_by_document,
    )
    if report.documents != readable_source_members:
        raise CorpusBuildError(
            "source/build accounting mismatch: "
            f"readable={readable_source_members}, documents={report.documents}"
        )
    if source_members != readable_source_members + len(hazards):
        raise CorpusBuildError(
            "source/build accounting mismatch: "
            f"source={source_members}, readable={readable_source_members}, "
            f"unreadable={len(hazards)}"
        )
    return replace(
        report,
        source_members=source_members,
        readable_source_members=readable_source_members,
        unreadable_source_members=len(hazards),
        source_hazards=tuple(hazards),
    )


def load_tf(out_dir: Path | str):
    """Load a generated dataset with the real Text-Fabric API."""
    tf = Fabric(locations=str(Path(out_dir)), silent="deep")
    good = tf.loadAll(silent="deep")
    if not good or tf.api is None:
        raise CorpusBuildError(f"Text-Fabric could not load generated graph in {out_dir}")
    return tf.api
