import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const {
  NAME_LIMIT,
  appArgsFromArgv,
  parseLaunchArgs,
  stripLaunchArgs,
} = require("../app/electron/launch.cjs");

test("launch parser accepts positional and flagged folder and project name", () => {
  const cwd = path.resolve("/tmp/games");
  assert.deepEqual(parseLaunchArgs(["my-game"], cwd), {
    folder: path.resolve(cwd, "my-game"),
    name: undefined,
    passthrough: [],
    error: "",
  });
  assert.deepEqual(parseLaunchArgs(["my-game", "  My   Game  "], cwd), {
    folder: path.resolve(cwd, "my-game"),
    name: "My Game",
    passthrough: [],
    error: "",
  });
  assert.deepEqual(
    parseLaunchArgs(
      ["--offline", "--folder", "my-game", "--name=Custom Title"],
      cwd,
    ),
    {
      folder: path.resolve(cwd, "my-game"),
      name: "Custom Title",
      passthrough: ["--offline"],
      error: "",
    },
  );
  assert.deepEqual(parseLaunchArgs(["~/rpg"], cwd), {
    folder: path.join(os.homedir(), "rpg"),
    name: undefined,
    passthrough: [],
    error: "",
  });
  assert.deepEqual(
    parseLaunchArgs(
      ["--remote-debugging-port=0", "my-game", "--name", "RPG"],
      cwd,
    ),
    {
      folder: path.resolve(cwd, "my-game"),
      name: "RPG",
      passthrough: ["--remote-debugging-port=0"],
      error: "",
    },
  );
});

test("launch parser rejects missing values, duplicate targets, and bad names", () => {
  const cwd = path.resolve("/tmp");
  assert.match(parseLaunchArgs(["--name", "RPG"], cwd).error, /folder/i);
  assert.match(parseLaunchArgs(["--folder"], cwd).error, /needs a value/);
  assert.match(parseLaunchArgs(["game", "--name"], cwd).error, /needs a value/);
  assert.match(
    parseLaunchArgs(["--folder=a", "b"], cwd).error,
    /one game folder/,
  );
  assert.match(
    parseLaunchArgs(["a", "--name=x", "y"], cwd).error,
    /one project name/,
  );
  assert.match(parseLaunchArgs(["a", "b", "c"], cwd).error, /at most one/);
  assert.match(parseLaunchArgs([""], cwd).error, /Choose a game folder/);
  assert.match(parseLaunchArgs(["a", "   "], cwd).error, /Type a name/);
  assert.match(
    parseLaunchArgs(["a", "x".repeat(NAME_LIMIT + 1)], cwd).error,
    /80 characters/,
  );
});

test("appArgsFromArgv locates app entry and stripLaunchArgs keeps persistent flags", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-launch-"));
  try {
    const appDir = path.join(tmp, "app");
    fs.mkdirSync(path.join(appDir, "electron"), { recursive: true });
    fs.writeFileSync(path.join(appDir, "electron", "main.cjs"), "");
    assert.deepEqual(
      appArgsFromArgv(
        ["electron", "--inspect=0", appDir, "--folder=game", "--offline"],
        appDir,
        tmp,
        false,
      ),
      ["--inspect=0", "--folder=game", "--offline"],
    );
    assert.deepEqual(
      appArgsFromArgv(
        [
          "electron",
          "--folder=game",
          "--name=Beta",
          "--allow-file-access-from-files",
          "--source-app-id",
          appDir,
        ],
        appDir,
        tmp,
        false,
      ),
      [
        "--folder=game",
        "--name=Beta",
        "--allow-file-access-from-files",
        "--source-app-id",
      ],
    );
    assert.deepEqual(
      appArgsFromArgv(
        [
          "electron",
          "--allow-file-access-from-files",
          "--source-app-id",
          appDir,
          "game",
          "Beta",
        ],
        appDir,
        tmp,
        false,
      ),
      ["--allow-file-access-from-files", "--source-app-id", "game", "Beta"],
    );
    assert.deepEqual(
      appArgsFromArgv(
        [
          "electron",
          appDir,
          "--name",
          "Game",
          "--original-process-start-time=1",
        ],
        path.join(tmp, "other-app"),
        tmp,
        false,
      ),
      ["--name", "Game", "--original-process-start-time=1"],
    );
    assert.deepEqual(
      stripLaunchArgs(["--offline", "--folder", "/games/a", "--name=A"]),
      ["--offline"],
    );
    assert.deepEqual(stripLaunchArgs(["--offline", "/games/a", "A"]), [
      "--offline",
    ]);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
