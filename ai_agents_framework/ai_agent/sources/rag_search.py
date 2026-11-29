#!/usr/bin/env python

import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli_argument_parser import RaisingArgumentParser


@dataclass(frozen=True)
class SearchParameters:
    search: str
    score_min: float = 0.0
    score_max: float = 1.0
    count: int = 5
    collection_use_regex: str = ".*"
    collection_avoid_regex: str = ""


def _compile_collection_regex(value: str, parameter_name: str) -> re.Pattern:
    try:
        return re.compile(value)
    except re.error as error:
        raise ValueError(f"invalid {parameter_name}: {error}") from error


def parse_parameters(parameters: list[str]) -> SearchParameters:
    """Parse filesystem-API name/value pairs and validate search controls."""
    if len(parameters) % 2 != 0:
        raise ValueError("parameters must be provided as name/value pairs")

    values = dict(zip(parameters[::2], parameters[1::2]))
    expected = {
        "search",
        "score_min",
        "score_max",
        "count",
        "collection_use_regex",
        "collection_avoid_regex",
    }
    unexpected = set(values) - expected
    if unexpected:
        raise ValueError(
            f"unexpected parameters: {', '.join(sorted(unexpected))}"
        )

    search = values.get("search", "").strip()
    if not search:
        raise ValueError("search must not be empty")

    try:
        score_min = float(values.get("score_min", "0.0"))
        score_max = float(values.get("score_max", "1.0"))
    except ValueError as error:
        raise ValueError("score_min and score_max must be numbers") from error
    if not math.isfinite(score_min) or not math.isfinite(score_max):
        raise ValueError("score_min and score_max must be finite")
    if score_min < 0 or score_max < 0:
        raise ValueError("score_min and score_max must not be negative")
    if score_min > score_max:
        raise ValueError("score_min must not be greater than score_max")

    try:
        count = int(values.get("count", "5"))
    except ValueError as error:
        raise ValueError("count must be an integer") from error
    if count <= 0:
        raise ValueError("count must be greater than zero")

    use_regex = values.get("collection_use_regex", ".*")
    avoid_regex = values.get("collection_avoid_regex", "")
    _compile_collection_regex(use_regex, "collection regex")
    if avoid_regex:
        _compile_collection_regex(avoid_regex, "collection regex")

    return SearchParameters(
        search=search,
        score_min=score_min,
        score_max=score_max,
        count=count,
        collection_use_regex=use_regex,
        collection_avoid_regex=avoid_regex,
    )


def _collection_name(collection: Any) -> str:
    return collection if isinstance(collection, str) else collection.name


def _query_collection(
    collection,
    query_embedding: list[float],
    parameters: SearchParameters,
) -> list[tuple[float, str]]:
    """Retrieve enough nearest neighbors to satisfy a bounded distance range."""
    collection_size = collection.count()
    if collection_size <= 0:
        return []

    requested = min(parameters.count, collection_size)
    matches: list[tuple[float, str]] = []
    while requested:
        response = collection.query(
            query_embeddings=[query_embedding],
            n_results=requested,
            include=["distances"],
        )
        ids = (response.get("ids") or [[]])[0]
        distances = (response.get("distances") or [[]])[0]
        matches = [
            (float(distance), str(record_id))
            for record_id, distance in zip(ids, distances)
            if distance is not None
            and parameters.score_min <= float(distance) <= parameters.score_max
        ]

        # Chroma returns neighbors in distance order. Keep expanding past a
        # lower cutoff, but stop once the batch reaches scores above the upper one.
        last_distance = distances[-1] if distances else None
        if (
            len(matches) >= parameters.count
            or requested >= collection_size
            or (last_distance is not None and last_distance > parameters.score_max)
        ):
            break
        requested = min(collection_size, max(requested + 1, requested * 2))

    return matches


def search_chroma(
    chroma_client,
    query_embedder,
    read_contents,
    parameters: SearchParameters,
) -> dict[str, Any]:
    """Search selected Chroma collections and return globally ranked chunks."""
    include = re.compile(parameters.collection_use_regex)
    avoid = (
        re.compile(parameters.collection_avoid_regex)
        if parameters.collection_avoid_regex
        else None
    )
    collections = {
        _collection_name(collection): collection
        for collection in chroma_client.list_collections()
    }
    selected_names = [
        name
        for name in sorted(collections)
        if include.search(name) and not (avoid and avoid.search(name))
    ]

    query_embedding = query_embedder.embed_query(parameters.search)
    candidates: list[tuple[float, str, str]] = []
    for name in selected_names:
        collection = collections[name]
        if isinstance(collection, str):
            collection = chroma_client.get_collection(name=name)
        candidates.extend(
            (score, name, record_id)
            for score, record_id in _query_collection(
                collection, query_embedding, parameters
            )
        )

    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    candidates = candidates[: parameters.count]
    documents = [
        {
            "collection": collection_name,
            "id": record_id,
            "score": score,
        }
        for score, collection_name, record_id in candidates
    ]
    if read_contents is not None and documents:
        contents = read_contents([document["id"] for document in documents])
        for document in documents:
            document["content"] = contents.get(document["id"], "")

    return {
        "error_code": 0,
        "error_msg": "success",
        "collections": selected_names,
        "count": len(documents),
        "documents": documents,
    }


def _make_content_reader(
    shared_api_dir: Path,
    main_service_name: str,
    outer_session_id: str,
):
    from fs_api_wrappers import (
        create_api_query_interruptible,
        execute_read_ids,
        generate_inner_session_id,
        get_normalized_api_queries,
    )

    normalized_api_queries = get_normalized_api_queries(
        shared_api_dir,
        main_service_name,
        {"read_id": re.compile(r".*ai_agent_rag_dispatcher_read_id.*")},
    )
    session_id = generate_inner_session_id(outer_session_id, "rag_search_read_id")
    read_query = create_api_query_interruptible(
        shared_api_dir, normalized_api_queries["read_id"], session_id
    )

    def read_contents(ids: list[str]) -> dict[str, str]:
        return execute_read_ids(
            read_query, session_id, timeout_elapsed=10 * len(ids), ids=ids
        )

    return read_contents


def main(
    shared_api_dir: Path,
    main_service_name: str,
    db_host: str,
    db_port: int,
    parameters: SearchParameters,
    outer_session_id: str = "rag_search",
    *,
    ids_only: bool = False,
) -> dict[str, Any]:
    import chromadb

    from embedding_model import get_embedding_model

    read_contents = None
    if not ids_only:
        read_contents = _make_content_reader(
            shared_api_dir, main_service_name, outer_session_id
        )
    chroma_client = chromadb.HttpClient(host=db_host, port=db_port)
    query_embedder = get_embedding_model()
    return search_chroma(chroma_client, query_embedder, read_contents, parameters)


if __name__ == "__main__":
    parser = RaisingArgumentParser(prog="Search RAG directly")
    parser.add_argument("-db_host", "--db_host", required=True)
    parser.add_argument("-db_port", "--db_port", required=True, type=int)
    parser.add_argument("-session_id", "--session_id", default="rag_search")
    parser.add_argument("--ids-only", action="store_true")
    parser.add_argument("shared_api_dir", type=Path)
    parser.add_argument("main_service_name")
    parser.add_argument("parameters", nargs="*")

    exit_code = 0
    try:
        args = parser.parse_args()
        parsed_parameters = parse_parameters(args.parameters)
        result = main(
            args.shared_api_dir,
            args.main_service_name,
            args.db_host,
            args.db_port,
            parsed_parameters,
            args.session_id,
            ids_only=args.ids_only,
        )
    except Exception as error:
        exit_code = 1
        result = {
            "error_code": exit_code,
            "error_msg": f"Couldn't search RAG documents, error: {error}",
            "collections": [],
            "count": 0,
            "documents": [],
        }
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(exit_code)
