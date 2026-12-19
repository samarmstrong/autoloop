import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

// Preserve quoted prompts and checks without passing user input to a shell.
function splitArgs(input: string): string[] {
  const args: string[] = [];
  let value = "";
  let quote = "";
  let started = false;
  for (let i = 0; i < input.length; i++) {
    const char = input[i];
    if (!quote && /\s/.test(char)) {
      if (started) args.push(value);
      started = false;
      value = "";
      continue;
    }
    started = true;
    if (char === "\\" && quote !== "'") {
      if (++i === input.length) throw new Error("Trailing escape");
      value += input[i];
    } else if (char === quote) {
      quote = "";
    } else if (!quote && (char === '"' || char === "'")) {
      quote = char;
    } else {
      value += char;
    }
  }
  if (quote) throw new Error("Unclosed quote");
  if (started) args.push(value);
  return args;
}

export default function autoloop(pi: ExtensionAPI) {
  pi.registerCommand("autoloop", {
    description: "Run autoloop CLI commands in this project",
    handler: async (input, ctx) => {
      try {
        const args = splitArgs(input);
        const result = await pi.exec("autoloop", args.length ? args : ["--help"], {
          cwd: ctx.cwd,
        });
        const output = [result.stdout, result.stderr].filter(Boolean).join("\n");
        ctx.ui.notify(output || "Done", result.code === 0 ? "info" : "error");
      } catch (error) {
        ctx.ui.notify(String(error), "error");
      }
    },
  });
}
