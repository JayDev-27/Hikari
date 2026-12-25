# Connect Hikari

## Choose the conversation model

Open **Settings → Providers → Conversation**. Select On this Mac for Ollama, NVIDIA NIM, Groq, Gemini, Claude, Mistral, OpenRouter, OpenAI, Cerebras or DeepSeek. OpenRouter offers a [free models router](https://openrouter.ai/openrouter/free). For [NVIDIA NIM](https://docs.api.nvidia.com/nim/reference/meta-llama-3_3-70b-instruct-infer), use an NVIDIA API key and an available chat model.

1. Select **Custom API** for another OpenAI-compatible service. Enter its base URL, such as `http://127.0.0.1:1234/v1`, and a model ID. Hikari adds `/chat/completions` and expects streamed text. Use HTTPS except on loopback. Keep credentials out of URLs.
2. Use **Add Key** or **Optional key** to store a key in macOS Keychain. Each custom base URL has its own key. To delete an old key, select the same URL and remove its key.
3. Open **Model ID** or **Edit endpoint**. **List available models** requests the provider's model list using its saved key. Choose a chat model that supports streaming. If listing is unsupported or the provider also lists non-chat models, enter a known chat model ID directly.
4. Send a test message in Chat and check the provider badge. The app restarts its managed core on a conversation or key change. A separately started core uses its own flags. A cloud failure can fall back to local Ollama.

Local Ollama is the default. A remote conversation provider may receive your messages, persona, conversation history and recalled memories. Changing a provider, model or key can restart the managed core. Finish any Voice Lab training first.

## Speech and local memory

In **Settings → Providers**, Listening and Voice each default to local processing. Listening supports local Hima-ASR or Whisper and remote Groq, OpenAI, ElevenLabs or Sarvam. Voice supports local Kokoro or macOS speech and remote Gemini, Sarvam, Cartesia or ElevenLabs. Remote services require a saved key and a separate opt-in per capability. Changing providers clears that consent. Listening sends microphone audio for transcription. Voice sends text for synthesis. Each can include sensitive personal information. Voice Lab recordings and adapters stay local. Only local Kokoro can use a trained adapter.

For semantic search, start Ollama locally and run `ollama pull embeddinggemma` or `ollama pull qwen3-embedding:0.6b` for the model chosen under Memory search. Indexing runs in quiet moments using the [local embedding API](https://docs.ollama.com/api/embed) on port 11434. When unavailable, Hikari still searches by words and trigrams. Changing the chat URL never reroutes embeddings.

**Performance** controls speech preloading, idle release, cache capacity and Ollama keep-alive. Profile and language changes take effect over the current connection. Select the chat model independently.

## Ask another agent

Install and sign in to the desired CLI on your Mac. Open the **/** menu in desktop Chat. Each request needs approval in a native dialog. Hikari sends the entered request from a temporary working directory. The agent may use its own account, configuration, permissions and services. Responses are displayed in Chat and stay outside Hikari's model context. Requests time out after two minutes. Cancelling a local process cannot undo work a remote service has already done.

| Example | Behavior |
|---|---|
| `/claude Explain how an index works` | Claude Code in print mode with built-in tools disabled and strict MCP configuration |
| `/codex Compare these two approaches…` | Codex CLI in an ephemeral, read-only sandbox |
| `/hermes Suggest a study plan` | [Hermes Agent](https://hermes-agent.nousresearch.com/docs/reference/cli-commands/) with one-shot stdin input |
| `/opencode Explain this error…` | OpenCode in plan mode with the selected free model |

[OpenCode limits free chat models to its own client](https://opencode.ai/docs/console/api/inference/). In **Settings → Connections**, click **Find free models** to list the installed CLI's current `opencode/*-free` options, then select and save one. Availability can change. There is no automatic paid fallback for this command.

## Use an MCP tool from Hikari

Save a trusted Streamable HTTP URL in **Settings → Connections**. One endpoint is supported at a time, without authentication. Clear the URL and save to disconnect. Type `/mcp list` in Chat to discover tools and input schemas. To use a tool, type its exact name and JSON arguments, for example `/mcp echo {"value":"hello"}` if the server offers an echo tool. Review the destination and arguments before approving. Tool results appear as text. Hikari does not execute instructions in a result.

## Control this Mac with an installed MCP helper

For [Peekaboo](https://github.com/openclaw/Peekaboo) or [MacOS-MCP](https://github.com/CursorTouch/MacOS-MCP), use a trusted installation in `~/.local/bin`, `/opt/homebrew/bin` or `/usr/local/bin`. Start with `/peekaboo list` or `/macos list`. Hikari starts `peekaboo mcp` or `macos-mcp serve` for the request and lists supported operations and input schemas. Send the tool name and JSON arguments after the same slash command.

Review each native prompt. An operation can read or change what's on screen. macOS may require Accessibility or Screen Recording permission for the helper. Hikari cannot grant permissions. These commands support a limited set of individual UI operations and exclude shell and script tools. Hikari does not choose or run these operations autonomously.

## Use Hikari from an MCP host

In **Settings → Connections → Use Hikari as an MCP server**, choose Codex, Claude Code, [Hermes](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp/) or JSON. Copy the generated registration command or config for this installation. Run the command in the intended project or merge the config into the client's existing settings. Keep Hikari running. Moving the app or repo may require updating this path.

The host launches a stdio process. `hikari_status` checks the running core. `ask_hikari` sends a normal turn to the active character. Only register it with trusted hosts. It shares history, memory, speech and tools with desktop Chat, can interrupt an ongoing reply, and may send conversation context to your selected cloud provider. Configure host approval for each call if needed.
