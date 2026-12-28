// record.js'i CS2 olmadan çalıştıran küçük oyun taklidi.
// Kullanım: node fake_cs2.js <record.js> <senaryo JSON>   -> stdout'a sonuç JSON'u
//
// CS2'nin bilinen huyları taklit edilir: komutlar bir sonraki karede işler, atlama
// hedefin biraz ilerisine düşer, atlamayla aynı karedeki spec_player yok sayılır,
// kayıtta 120 FPS, kayıt dışında gerçek zamanlı akar.
'use strict';
const fs = require('fs');
const vm = require('vm');

const [, , scriptPath, scenarioJson] = process.argv;
const scenario = { seekOvershoot: 3, ignoreSpec: 0, brokenSlots: [], hitchEvery: 0, dieAtTick: 0, slowMenu: false, blindAfterSeek: 0, noTargetAfterSeek: 0, ...JSON.parse(scenarioJson || '{}') };

let now = 1000;
let tick = null;
let paused = false;
let playing = false;
let recording = null;
let slot = 9;
let mode = 3;
let ignoreSpec = scenario.ignoreSpec;
let queue = [];
let quit = false;
let frame = 0;
let playdemoCount = 0;
let recordName = null;
let blind = 0;
let noTarget = 0;
const INVALID_HANDLE = 0xffffffff;
const result = { recordings: [], log: [], commands: [], seeks: 0 };
const steamId = (s) => String(1000 + s);

function execute(commands) {
	const seeking = commands.some((c) => c.startsWith('demo_gototick'));
	for (const c of commands) {
		result.commands.push(c);
		const [name, ...args] = c.split(' ');
		if (name === 'playdemo') {
			playdemoCount++;
			if (!scenario.slowMenu || playdemoCount > 1) {
				playing = true;
				tick = 0;
			}
		} else if (name === 'demo_gototick') {
			if (recording) throw new Error('kayit sirasinda atlama');
			result.seeks++;
			now += 3000;
			tick = Number(args[0]) + scenario.seekOvershoot;
			slot = 9;
			blind = scenario.blindAfterSeek;
			noTarget = scenario.noTargetAfterSeek;
		} else if (name === 'demo_pause') paused = true;
		else if (name === 'demo_resume') paused = false;
		else if (name === 'spec_mode') mode = 2;
		else if (name === 'spec_player') {
			if (seeking || mode !== 2 || scenario.brokenSlots.includes(Number(args[0]))) continue;
			if (ignoreSpec > 0) ignoreSpec--;
			else slot = Number(args[0]);
		} else if (c.startsWith('mirv_streams record name')) recordName = c.match(/"(.*)"/)[1];
		else if (c === 'mirv_streams record start') {
			if (recording) throw new Error('ic ice kayit');
			recording = { name: recordName, start: tick, slots: [], frames: 0 };
		} else if (c === 'mirv_streams record end') {
			result.recordings.push({ ...recording, end: tick, slots: [...new Set(recording.slots)] });
			recording = null;
		} else if (name === 'quit') quit = true;
	}
}

const controller = (s) => ({ getSteamId: () => BigInt(steamId(s)), getPlayerPawnHandle: () => 100 });
const entities = {
	100: { getObserverMode: () => mode, getObserverTargetHandle: () => (noTarget ? INVALID_HANDLE : 200) },
	200: { getPlayerControllerHandle: () => slot },
};
let listener = null;
const mirv = {
	message: (m) => result.log.push(m.replace('[fragmovie] ', '').trim()),
	exec: (c) => queue.push(c),
	isPlayingDemo: () => playing,
	getDemoTick: () => (playing && !blind ? Math.floor(tick) : undefined),
	getEntityFromSplitScreenPlayer: () => controller(0),
	isHandleValid: (h) => h !== INVALID_HANDLE,
	getHandleEntryIndex: (h) => {
		if (h === INVALID_HANDLE) throw new Error('gecersiz tanitici kullanildi');
		return h;
	},
	getEntityFromIndex: (i) => entities[i] || controller(i),
	events: { clientFrameStageNotify: { on: (_, callback) => (listener = callback) } },
};

class FakeDate extends Date {}
FakeDate.now = () => now;
vm.runInNewContext(fs.readFileSync(scriptPath, 'utf8'), { mirv, Date: FakeDate });

while (!quit && ++frame < 3_000_000) {
	const commands = queue;
	queue = [];
	execute(commands);
	if (quit) break;
	now += 16;
	if (noTarget) noTarget--;
	if (blind) blind--;
	else if (playing && !paused) {
		tick += recording ? 64 / 120 : 1.024;
		if (scenario.hitchEvery && !recording && frame % scenario.hitchEvery === 0) tick += 30;
		if (scenario.dieAtTick && tick >= scenario.dieAtTick) playing = false;
	}
	if (recording) {
		recording.frames++;
		recording.slots.push(slot);
	}
	for (const curStage of [0, 12]) for (const isBefore of [true, false]) listener({ curStage, isBefore });
}
result.quit = quit;
process.stdout.write(JSON.stringify(result));
