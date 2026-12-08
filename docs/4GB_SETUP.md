# Running on 4 GB system RAM

Use the opt-in `config.4gb.example.toml` preset. It does not overwrite your
existing configuration, permissions, or files.

**Easiest on Windows:** double-click `start-4gb.cmd` in the downloaded project.
It sets the working directory automatically, even if launched from elsewhere.
Keep the entire project folder together; the launcher is not a standalone app.
Run `setup.cmd` first if HINATA has not been installed. The model download below
is only needed once (skip it if Ollama already reported success).

Alternatively, from the project folder:

```powershell
ollama pull qwen2.5:0.5b-instruct-q4_K_M
.\hinata.cmd --config config.4gb.example.toml --fast gui
```

The download needs internet once. The preset does not download models silently.
It uses one shared 0.5B quantized model, at most a 2048-token context, two CPU
threads, a 64-token processing batch, 256-token default output, and a 30-second
idle retention interval. Explicit task-specific generation allowances remain
available for planning/coding. Close unused browsers and other memory-heavy apps.

NVIDIA acceleration is **not disabled**: Ollama selects GPU offload according to
its installed drivers/backend. Verify actual offload with `ollama ps` during a
reply; a GPU name alone is not proof it is being used. No accelerated profile or
large multi-model fleet is enabled. Models may unload sooner under memory pressure.

The preset disables optional thinking passes, wake-word listening and Ultron,
uses tiny INT8 transcription, and limits parallel read workers to one. Owner-started
goals and their approvals/verification still work. A small model remains limited
on difficult reasoning: this is a memory-conscious preset, not a guarantee of
large-model intelligence or zero swapping. GPU VRAM is separate from system RAM.

Measure on the actual PC:

```powershell
.\hinata.cmd --config config.4gb.example.toml model benchmark --iterations 3
```

To revert, launch normally without `--config config.4gb.example.toml`.
