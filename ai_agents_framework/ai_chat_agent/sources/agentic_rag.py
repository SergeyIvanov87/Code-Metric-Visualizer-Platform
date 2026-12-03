#!/usr/bin/env python

#https://docs.langchain.com/oss/python/deepagents/retrieval

from pathlib import Path

import argparse
import json
import os
import sys

import llama_cpp
from inference_config import load_inference_config, model_options

from langchain.agents import create_agent
from langchain_community.chat_models import ChatLlamaCpp
from llama_cpp.llama_chat_format import Jinja2ChatFormatter
import requests
from tqdm import tqdm

from tool_factory.langchain import create_filesystem_api_tool

from collections.abc import Callable

# some models do not reliably select tools automatically; its documentation recommends forcing the tool choice
# need to define middleware explicitly
from langchain.agents.middleware import (
    ModelRequest,
    ModelResponse,
    wrap_model_call,
)
from langchain.messages import ToolMessage

NULL_SAFE_QWEN_CHAT_TEMPLATE_PATH = Path(__file__).with_name(
    "qwen3_null_safe_chat_template.jinja"
)
RAG_SEARCH_SCHEMA_PATH = Path("/API/deps/rag-subsystem/rag_search.json")


def create_null_safe_qwen_chat_handler(
    chat_template_path: Path,
):
    """Create a llama.cpp handler from a null-safe Qwen Jinja template."""

    try:
        chat_template = chat_template_path.read_text(encoding="utf-8")
    except OSError as error:
        raise RuntimeError(
            f"Unable to load Qwen chat template: {chat_template_path}"
        ) from error

    if not chat_template.strip():
        raise RuntimeError(
            f"Qwen chat template is empty: {chat_template_path}"
        )

    return Jinja2ChatFormatter(
        template=chat_template,
        eos_token="<|im_end|>",
        bos_token="",
    ).to_chat_handler()


def load_null_safe_qwen_model(
    model_path: Path,
    chat_template_path: Path = NULL_SAFE_QWEN_CHAT_TEMPLATE_PATH,
) -> ChatLlamaCpp:
    """Load a Qwen GGUF with the standalone null-safe chat template."""

    options = model_options(load_inference_config(), llama_cpp)
    chat_handler = create_null_safe_qwen_chat_handler(chat_template_path)

    backend_options = options.pop("model_kwargs")
    return ChatLlamaCpp(
        model_path=str(model_path.as_posix()),
        temperature=0,
        max_tokens=1024,
        top_p=0.9,
        repeat_penalty=1.1,
        **options,
        model_kwargs={**backend_options, "chat_handler": chat_handler},
        verbose=True,
    )


def retrieved_source_ids(messages, tool_name: str) -> list[str]:
    """Collect verified document IDs from successful knowledge-base tools."""

    source_ids = []
    for message in messages:
        if (
            not isinstance(message, ToolMessage)
            or message.name != tool_name
            or message.status != "success"
        ):
            continue

        response = message.artifact
        if not isinstance(response, dict):
            continue

        for document in response.get("documents", []):
            if not isinstance(document, dict):
                continue
            document_id = document.get("id")
            if document_id is None:
                continue
            document_id = str(document_id)
            if document_id not in source_ids:
                source_ids.append(document_id)

    return source_ids


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="Agentic RAG")
    parser.add_argument(
        "-system_prompt",
        "--system_prompt",
        type=str,
        help="System prompt",
    )
    parser.add_argument(
        "-user_prompt",
        "--user_prompt",
        type=str,
        help="User prompt",
    )
    parser.add_argument(
        "-db_host",
        "--db_host",
        type=str,
        help="hostname of address of a Vector DB service",
    )
    parser.add_argument(
        "-db_port",
        "--db_port",
        type=int,
        help="the listening port of a Vector DB service",
    )

    parser.add_argument(
        "-session_id",
        "--session_id",
        type=str,
        help="Session ID"
    )
    parser.add_argument(
        "shared_api_dir", type=Path, help="Root path of the mounted API dir"
    )
    parser.add_argument("main_service_name", type=str, help="the main service name")
    parser.add_argument("assets_models", help="Path to the root directory with models")
    args = parser.parse_args()

    #model_name = "llama-2-7b-chat.Q2_K.gguf"#"llama-2-7b-chat.Q4_K_M.gguf"#"Hermes-2-Pro-Llama-3-8B-GGUF"
    model_name = "Qwen3-4B-Q4_K_M.gguf"
    model_path = Path(args.assets_models) / model_name

    if not os.path.exists(model_path):
        print(f"Downloading {model_path}...", file=sys.stderr)
        # You may want to replace the model URL by another of your choice
        #model_url = "https://huggingface.co/TheBloke/Llama-2-7B-Chat-GGUF/resolve/main/" + model_name
        #model_url = "https://huggingface.co/TheBloke/Llama-2-7B-Chat-GGUF/resolve/main/" + model_name
        model_url = "https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/" + model_name
        model_url = "https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf"
        response = requests.get(model_url, stream=True)
        total_size = int(response.headers.get('content-length', 0))

        with open(model_path, 'wb') as f:
            for data in tqdm(response.iter_content(chunk_size=4096), total=total_size//4096):
                f.write(data)
        print("Download complete!", file=sys.stderr)

    null_safe_qwen_model = load_null_safe_qwen_model(model_path)

    rag_search_tool = create_filesystem_api_tool(
        RAG_SEARCH_SCHEMA_PATH,
        api_mount_point=args.shared_api_dir,
        session_id_prefix=args.session_id or "agentic_rag",
    )

    FORCED_RETRIEVAL_CHOICE = {
        "type": "function",
        "function": {
            "name": rag_search_tool.name,
        },
    }


    @wrap_model_call
    def force_initial_retrieval(
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        """Require one successful retrieval before allowing a final answer."""

        last_message = request.messages[-1] if request.messages else None

        if isinstance(last_message, ToolMessage):
            if last_message.status == "success":
                print(
                    "[MIDDLEWARE] Successful retrieval; allowing final answer",
                    flush=True,
                    file=sys.stderr,
                )
                return handler(request)

            error_count = sum(
                1
                for message in request.messages
                if (
                    isinstance(message, ToolMessage)
                    and message.name == rag_search_tool.name
                    and message.status == "error"
                )
            )

            print(
                f"[MIDDLEWARE] Retrieval failed; error count={error_count}",
                flush=True,
                file=sys.stderr,
            )

            if error_count >= 2:
                raise RuntimeError(
                    "Knowledge-base retrieval failed twice; "
                    "refusing to generate an ungrounded answer."
                )

            # Give the model the validation error and force it to try again.
            return handler(
                request.override(
                    tool_choice=FORCED_RETRIEVAL_CHOICE,
                )
            )

        print(
            f"[MIDDLEWARE] Forcing {rag_search_tool.name}",
            flush=True,
            file=sys.stderr,
        )

        return handler(
            request.override(
                tool_choice=FORCED_RETRIEVAL_CHOICE,
            )
        )

    null_safe_qwen_agent = create_agent(
        model=null_safe_qwen_model,
        tools=[rag_search_tool],
        middleware=[force_initial_retrieval],
        system_prompt = args.system_prompt,
        debug=False,
    )

    result = null_safe_qwen_agent.invoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": args.user_prompt,
                }
            ]
        }
    )

    print(
        json.dumps(
            {
                "response": result["messages"][-1].content,
                "source_ids": retrieved_source_ids(
                    result["messages"],
                    rag_search_tool.name,
                ),
            }
        )
    )
