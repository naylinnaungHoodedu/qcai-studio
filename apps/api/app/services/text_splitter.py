"""The span splitter: langchain-text-splitters 1.1.2's RecursiveCharacterTextSplitter, vendored (P2-12-D-46).

Spans (app.services.spans) and the frozen AC-2-5 search (app.services.retrieval_legacy_p1) split text with
RecursiveCharacterTextSplitter(chunk_size=..., chunk_overlap=...) and nothing else of the package: the default separators
("\\n\\n", "\\n", " ", ""), each separator kept at the start of the piece that follows it (keep_separator=True), literal
separators (is_separator_regex=False), len as the length function and stripped chunks (strip_whitespace=True). The
package needed langchain-core, and through it langsmith and orjson, whose four advisories (PYSEC-2026-4403 to
PYSEC-2026-4406) have no fixed release; this copy ends that dependency.

It is the upstream code of langchain_text_splitters/character.py (RecursiveCharacterTextSplitter._split_text,
split_text, _split_text_with_regex) and langchain_text_splitters/base.py (TextSplitter.__init__'s checks, _join_docs,
_merge_splits) at 1.1.2, with the options above fixed, so the branches for other options are gone. Two upstream lines are
not copied because they cannot run with these options: _split_text_with_regex's even-length branch (re.split with one
capturing group always returns an odd number of parts) and _merge_splits' warning for a chunk longer than chunk_size (every
piece it merges is shorter than chunk_size, and with the empty merge separator its running total never exceeds
chunk_size). Nothing else differs, and the chunks are identical: tests/test_text_splitter.py compares every chunk of the
real corpus and of synthetic cases with tests/data/text_splitter_langchain_1_1_2.json, which
scripts/record_text_splitter_fixture.py records from the package itself and refuses to write unless this copy agrees.

The config packages' span_identity.splitter block names the algorithm, not an installed distribution: UPSTREAM is what
spans.check_library_versions compares it with. Any change to this module's output changes span ids and needs a new
span scheme.

Licence of the copied code (the langchain-ai/langchain repository; the 1.1.2 wheel declares "License: MIT"):

MIT License

Copyright (c) LangChain, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from __future__ import annotations

import re

# The (library, version, class) this module reproduces: the config packages' span_identity.splitter names it.
UPSTREAM = ("langchain-text-splitters", "1.1.2", "RecursiveCharacterTextSplitter")
SEPARATORS = ("\n\n", "\n", " ", "")


def _split_text_with_regex(text: str, separator: str) -> list[str]:
    """Upstream _split_text_with_regex with keep_separator=True ("start"): each separator starts the next piece."""
    if separator:
        # The parentheses in the pattern keep the delimiters in the result.
        splits_ = re.split(f"({separator})", text)
        splits = [splits_[i] + splits_[i + 1] for i in range(1, len(splits_), 2)]
        splits = [splits_[0], *splits]
    else:
        splits = list(text)
    return [s for s in splits if s]


class RecursiveCharacterTextSplitter:
    """Split text by trying "\\n\\n", then "\\n", then " ", then single characters (upstream class of the same name)."""

    def __init__(self, chunk_size: int = 4000, chunk_overlap: int = 200) -> None:
        if chunk_size <= 0:
            msg = f"chunk_size must be > 0, got {chunk_size}"
            raise ValueError(msg)
        if chunk_overlap < 0:
            msg = f"chunk_overlap must be >= 0, got {chunk_overlap}"
            raise ValueError(msg)
        if chunk_overlap > chunk_size:
            msg = (
                f"Got a larger chunk overlap ({chunk_overlap}) than chunk size "
                f"({chunk_size}), should be smaller."
            )
            raise ValueError(msg)
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap  # spans.build_spans reads it, as it read the upstream attribute

    def split_text(self, text: str) -> list[str]:
        """Split the input text into smaller chunks based on the default separators."""
        return self._split_text(text, list(SEPARATORS))

    def _split_text(self, text: str, separators: list[str]) -> list[str]:
        """Split incoming text and return chunks."""
        final_chunks = []
        # Get appropriate separator to use
        separator = separators[-1]
        new_separators = []
        for i, s_ in enumerate(separators):
            separator_ = re.escape(s_)
            if not s_:
                separator = s_
                break
            if re.search(separator_, text):
                separator = s_
                new_separators = separators[i + 1 :]
                break

        separator_ = re.escape(separator)
        splits = _split_text_with_regex(text, separator_)

        # Now go merging things, recursively splitting longer texts. The separator is already in the pieces
        # (keep_separator), so they merge with "".
        good_splits = []
        for s in splits:
            if len(s) < self._chunk_size:
                good_splits.append(s)
            else:
                if good_splits:
                    merged_text = self._merge_splits(good_splits)
                    final_chunks.extend(merged_text)
                    good_splits = []
                if not new_separators:
                    final_chunks.append(s)
                else:
                    other_info = self._split_text(s, new_separators)
                    final_chunks.extend(other_info)
        if good_splits:
            merged_text = self._merge_splits(good_splits)
            final_chunks.extend(merged_text)
        return final_chunks

    @staticmethod
    def _join_docs(docs: list[str]) -> str | None:
        text = "".join(docs).strip()
        return text or None

    def _merge_splits(self, splits: list[str]) -> list[str]:
        """Upstream _merge_splits with the empty separator (its length, 0, drops out of every sum)."""
        docs = []
        current_doc: list[str] = []
        total = 0
        for d in splits:
            len_ = len(d)
            if total + len_ > self._chunk_size:
                if len(current_doc) > 0:
                    doc = self._join_docs(current_doc)
                    if doc is not None:
                        docs.append(doc)
                    # Keep on popping if:
                    # - we have a larger chunk than in the chunk overlap
                    # - or if we still have any chunks and the length is long
                    while total > self._chunk_overlap or (total + len_ > self._chunk_size and total > 0):
                        total -= len(current_doc[0])
                        current_doc = current_doc[1:]
            current_doc.append(d)
            total += len_
        doc = self._join_docs(current_doc)
        if doc is not None:
            docs.append(doc)
        return docs
