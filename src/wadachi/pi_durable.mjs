// Writes a carried-over conversation into Pi Durable storage, with the installed package's own API.
// Used by `wadachi resume --to pi-durable` and `--to pi-roam`; see docs/resume.md.
//
//   node pi_durable.mjs FILE KIND MODULES < {"messages": [{"message", "human"}...], "model": {...}?}
//   KIND: sqlite (a storage file of its own) or roam (a Pi Roam session's store)
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

const [file, kind, modules] = process.argv.slice(2);
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { messages, model } = JSON.parse(Buffer.concat(chunks).toString("utf8"));

// The packages belong to the user's project, not to this file, so they are looked up from there.
const home = (from, name) => {
	for (let folder = realpathSync(from); ; folder = dirname(folder)) {
		const found = join(folder, "node_modules", name);
		if (existsSync(join(found, "package.json"))) return realpathSync(found);
		if (folder === dirname(folder)) throw new Error(`${name} is not installed beside ${from}`);
	}
};
const load = (folder, sub = ".") => {
	let entry = JSON.parse(readFileSync(join(folder, "package.json"), "utf8")).exports[sub];
	while (entry !== null && typeof entry === "object") entry = entry.import ?? entry.node ?? entry.default;
	if (typeof entry !== "string") throw new Error(`${folder} has no ${sub}: another version of Pi than this was made for`);
	return import(pathToFileURL(join(folder, entry)).href);
};
const durableHome = home(dirname(modules), "@earendil-works/pi-durable");
const chordHome = home(durableHome, "@earendil-works/chord");
const { BACKGROUND_CONTEXT: context } = await load(chordHome, "./context");
const { createModels } = await load(home(durableHome, "@earendil-works/pi-ai"), "./models");
const durable = await load(durableHome);

let storage;
let closeStore = async () => {};
if (kind === "roam") {
	const { openStore, sqliteBackend } = await load(chordHome);
	const { openNodeSqliteDatabase } = await load(chordHome, "./sqlite/node");
	const { StoreStorage } = await load(durableHome, "./storage/store");
	const store = await openStore(sqliteBackend(await openNodeSqliteDatabase(file)), context);
	closeStore = () => store.close(context);
	storage = await StoreStorage.open(store, "pi.harness.durable", context);
} else {
	storage = await (await load(durableHome, "./storage/sqlite/node")).openNodeSqliteStorage(file);
}

// Pi Roam shows an input without an author as an agent's. The person's own messages get the one person who has
// written in the session; with none, or several, nothing says whose they were, and they stay unattributed.
const ROAM_INPUT = "pi.harness.input";
async function onlyPerson(root) {
	const people = new Map();
	await root.commit(async (tx) => {
		let cursor;
		do {
			const page = await tx.scanEntries({ conversationId: root.id }, 200, cursor);
			for (const { kind, data } of page.items) {
				if (kind === ROAM_INPUT && data?.author?.kind === "person") people.set(data.author.person, data.author);
			}
			cursor = page.next;
		} while (cursor !== undefined);
	}, context);
	return people.size === 1 ? [...people.values()][0] : undefined;
}

const harness = await durable.Harness.open(storage, { models: createModels(), registry: durable.createRegistry() }, context);
try {
	const root = await harness.root(context, kind === "roam" || !model ? undefined : { agent: { model } });
	const kinds = { user: durable.UserEntry, assistant: durable.AssistantEntry, toolResult: durable.ToolResultEntry };
	const person = kind === "roam" ? await onlyPerson(root) : undefined;
	// One commit: the whole conversation is there, or none of it.
	await root.commit(async (tx) => {
		for (const { message, human } of messages) {
			if (human && person) {
				const { person: id, name } = person;
				const attribute = (text) => text.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
				const sender = `<sender kind="person" person="${attribute(id)}" name="${attribute(name ?? "")}"/>`;
				const content = [{ type: "text", text: sender }, ...message.content];
				const data = { author: person };
				await tx.appendEntry(root.id, { kind: ROAM_INPUT, data, model: [{ ...message, content }] });
				continue;
			}
			const draft = { model: [message] };
			if (message.role === "toolResult") draft.data = { diagnostics: [] };
			await tx.appendEntry(kinds[message.role], root.id, draft);
		}
	}, context);
	console.log(root.id);
} finally {
	await harness.close(context);
	await closeStore();
}
