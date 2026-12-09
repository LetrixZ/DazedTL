const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const NAME_LIMIT = 80;

function expandHome(value) {
  if (value === "~") return os.homedir();
  if (value.startsWith("~/") || value.startsWith("~\\"))
    return path.join(os.homedir(), value.slice(2));
  return value;
}

function normalizeProjectName(value) {
  const name = value.trim().replace(/\s+/g, " ");
  if (!name) return { error: "Type a name for the project." };
  if (name.length > NAME_LIMIT)
    return { error: `Keep the name to ${NAME_LIMIT} characters.` };
  return { name };
}

/**
 * Parses CLI launch arguments for opening/creating a project folder and
 * optionally naming it, while preserving unknown flags (such as --offline or
 * Chromium switches) in `passthrough`.
 * @param {string[]} args
 * @param {string} [cwd]
 * @returns {{ folder: string | null, name: string | undefined, passthrough: string[], error: string }}
 */
function parseLaunchArgs(args, cwd = process.cwd()) {
  /** @type {string | undefined} */
  let folder;
  /** @type {string | undefined} */
  let name;
  let folderFromFlag = false;
  let afterDoubleDash = false;
  /** @type {string[]} */
  const passthrough = [];
  const fail = (/** @type {string} */ error) => ({
    folder: null,
    name: undefined,
    passthrough,
    error,
  });

  for (let index = 0; index < args.length; index++) {
    const word = args[index];
    if (!afterDoubleDash && word === "--") {
      afterDoubleDash = true;
      continue;
    }
    if (
      !afterDoubleDash &&
      (word === "--folder" || word.startsWith("--folder="))
    ) {
      const value =
        word === "--folder" ? args[++index] : word.slice("--folder=".length);
      if (value === undefined) return fail("--folder needs a value.");
      if (folder !== undefined) return fail("Specify at most one game folder.");
      folder = value;
      folderFromFlag = true;
      continue;
    }
    if (!afterDoubleDash && (word === "--name" || word.startsWith("--name="))) {
      const value =
        word === "--name" ? args[++index] : word.slice("--name=".length);
      if (value === undefined) return fail("--name needs a value.");
      if (name !== undefined) return fail("Specify at most one project name.");
      name = value;
      continue;
    }
    if (!afterDoubleDash && word.startsWith("-")) {
      passthrough.push(word);
      continue;
    }
    if (folder === undefined) folder = word;
    else if (folderFromFlag) return fail("Specify at most one game folder.");
    else if (name === undefined) name = word;
    else return fail("Pass at most one game folder and one project name.");
  }

  if (folder === undefined && name !== undefined)
    return fail("Specify a game folder when giving a project name.");
  if (folder === "") return fail("Choose a game folder.");

  let cleanName;
  if (name !== undefined) {
    const checked = normalizeProjectName(name);
    if (checked.error) return fail(checked.error);
    cleanName = checked.name;
  }

  return {
    folder: folder !== undefined ? path.resolve(cwd, expandHome(folder)) : null,
    name: cleanName,
    passthrough,
    error: "",
  };
}

function realpathOrNull(target) {
  try {
    return fs.realpathSync(target);
  } catch {
    return null;
  }
}

/**
 * Extracts application arguments from `process.argv` or Electron's
 * `second-instance` `commandLine` by skipping the executable and app folder.
 * @param {string[]} argv
 * @param {string} appPath
 * @param {string} [cwd]
 * @param {boolean} [isPackaged]
 * @returns {string[]}
 */
function appArgsFromArgv(
  argv,
  appPath,
  cwd = process.cwd(),
  isPackaged = false,
) {
  if (isPackaged) return argv.slice(1);
  const resolvedApp = path.resolve(appPath);
  const realApp = realpathOrNull(resolvedApp);
  for (let index = 1; index < argv.length; index++) {
    const arg = argv[index];
    if (arg.startsWith("-")) continue;
    const candidate = path.resolve(cwd, arg);
    if (
      candidate === resolvedApp ||
      (realApp !== null && realpathOrNull(candidate) === realApp) ||
      (path.basename(candidate) === "app" &&
        fs.existsSync(path.join(candidate, "electron", "main.cjs")))
    )
      return [...argv.slice(1, index), ...argv.slice(index + 1)];
  }
  return argv.slice(2);
}

/**
 * Removes startup project folder/name arguments so an update relaunch keeps
 * only persistent runtime switches such as `--offline`.
 * @param {string[]} args
 * @returns {string[]}
 */
function stripLaunchArgs(args) {
  return parseLaunchArgs(args).passthrough;
}

module.exports = {
  NAME_LIMIT,
  appArgsFromArgv,
  parseLaunchArgs,
  stripLaunchArgs,
};
