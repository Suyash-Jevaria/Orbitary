# The private folder (optional)

A `private\` folder next to `Orbitary.pyw` holds settings for one PC only. It is in `.gitignore` and never pushed or
included in a release. Without it, Orbitary works out everything by itself (the normal case). The demo ignores it.

All three files are optional JSON.

## app.json
```json
{
  "name": "My Assistant",          // shown in the window, taskbar, notifications, Telegram; also names the
                                   // Documents folders: "<name> Library", "<name> Research"
  "library": "~/Documents/Old Name Library",    // keep using folders made under an earlier name (optional)
  "research": "~/Documents/Old Name Research",
  "port": 8195,                    // the app's own port
  "llama_port": 8181,              // the AI engine's port
  "ai": "D:\\models\\ai",          // where the ai folder is, if not next to the app
  "engine_exe": "Orbitary Engine.exe",
  "updates": false,                // false: no in-app updates (for a copy run from git)
  "defaults": {"reasoning": "low"} // settings used until changed in Settings
}
```

## engine.json
Fixed launch settings. When this file exists the app starts the engine with exactly these arguments: no card
detection, no "less graphics memory" retry. `{AI}`, `{DATA}` and `{LLAMA_PORT}` are filled in.
```json
{
  "key": "full",
  "model": "{AI}/model/full/model-00001-of-00002.gguf",
  "vision": "{AI}/model/vision/mmproj.gguf",
  "ctx": 65536,
  "env": {"LLAMA_MOE_CACHE_DIRECT_IO": "0"},
  "args": ["-m", "{AI}/model/full/model-00001-of-00002.gguf", "--port", "{LLAMA_PORT}", "..."],
  "vision_args": ["--mmproj", "{AI}/model/vision/mmproj.gguf", "--no-mmproj-offload"],
  "on": "text shown as what the AI runs on"
}
```

## prompts.json
```json
{
  "add": {"main": "One more line for the main instructions."},
  "replace": {"study": "A whole prompt of your own instead of the built-in one."}
}
```
Prompt keys are the ones on the Instructions page. Edits made on that page still win over both.
