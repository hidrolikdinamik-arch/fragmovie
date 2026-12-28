// HLAE'nin (AfxHookSource2, 2.190+) CS2 içinde çalıştırdığı kayıt betiği.
// recorder.py aşağıdaki JOBS satırını doldurup work klasörüne yazar; elle düzenleme.
//
// Her parça için: seek -> arriving -> aiming -> settling -> starting -> recording -> closing
{
	const JOBS = /*__JOBS__*/ null;

	const ID = 'cs2-fragmovie';
	const FRAME_START = 0;
	const OBSERVER_MODE_POV = 2;

	const LEAD = 64; // kayıttan bu kadar tick önceye atlanır
	const ARRIVAL_WINDOW = 24;
	const PAUSE_BEFORE = 4;
	const FIRST_SAFE_TICK = 96; // demo başındaki tick'lerde komutlar atlanabiliyor
	const SETTLE_MS = 2000; // atlamadan sonraki yükleme ve renk geçişi kaybolsun
	const CLOSE_MS = 1000;
	const REPLAY_DEMO_MS = 90000; // menü hazır olmadan verilen playdemo boşa gidebilir
	const DEMO_LOAD_MS = 240000;
	const SEEK_MS = 120000;
	const DEMO_GONE_MS = 30000; // atlama sırasında tick kısa süre okunamayabilir
	const MAX_ATTEMPTS = 4;

	let state = 'boot';
	let since = 0;
	let index = 0;
	let attempts = 0;
	let previousTick = null;
	let jumped = false;
	let lastAim = 0;
	let demoRetried = false;
	let goneSince = null;

	const log = (text) => mirv.message(`[fragmovie] ${text}\n`);
	const run = (commands) => commands.forEach((c) => mirv.exec(c));

	function go(next) {
		state = next;
		since = Date.now();
	}
	const elapsed = () => Date.now() - since;

	function quit(reason) {
		log(reason);
		go('done');
		mirv.exec('quit');
	}

	function entity(handle) {
		return mirv.isHandleValid(handle) ? mirv.getEntityFromIndex(mirv.getHandleEntryIndex(handle)) : null;
	}

	// Kameranın gözünden baktığı oyuncu: { slot, steamId } ya da null.
	function spectated() {
		const me = mirv.getEntityFromSplitScreenPlayer(0);
		const pawn = me && entity(me.getPlayerPawnHandle());
		if (!pawn || pawn.getObserverMode() !== OBSERVER_MODE_POV) return null;
		const target = entity(pawn.getObserverTargetHandle());
		if (!target) return null;
		const handle = target.getPlayerControllerHandle();
		const controller = entity(handle);
		return controller
			? { slot: mirv.getHandleEntryIndex(handle), steamId: String(controller.getSteamId()) }
			: null;
	}

	function onTarget(job) {
		const seen = spectated();
		if (!seen) return false;
		return job.steamId === '0' ? seen.slot === job.slot : seen.steamId === job.steamId;
	}

	function aim(job) {
		// spec_mode, spec_player'dan önce gelmeli; yoksa kamera serbest modda kalabiliyor.
		run(['spec_mode 1', `spec_player ${job.slot}`]);
		lastAim = Date.now();
	}

	function nextJob() {
		index++;
		attempts = 0;
		if (index >= JOBS.jobs.length) quit('BITTI');
		else go('seek');
	}

	function retry(job, reason) {
		if (attempts >= MAX_ATTEMPTS) {
			log(`ATLANDI ${index + 1}/${JOBS.jobs.length} ${job.label}: ${reason}`);
			nextJob();
		} else {
			go('seek');
		}
	}

	const states = {
		boot() {
			log(`YUKLENDI ${JOBS.jobs.length}`);
			run(JOBS.beforeDemo);
			go('loading');
		},

		loading(tick) {
			if (tick !== null && tick >= FIRST_SAFE_TICK) {
				run(JOBS.setup);
				go('seek');
			} else if (elapsed() > DEMO_LOAD_MS) {
				quit('HATA demo acilmadi');
			} else if (tick === null && !demoRetried && elapsed() > REPLAY_DEMO_MS) {
				demoRetried = true;
				run(JOBS.beforeDemo);
			}
		},

		seek(tick, job) {
			const target = Math.max(FIRST_SAFE_TICK, job.start - LEAD);
			attempts++;
			jumped = false;
			if (tick < target || tick > target + ARRIVAL_WINDOW) mirv.exec(`demo_gototick ${target}`);
			go('arriving');
		},

		arriving(tick, job) {
			const target = Math.max(FIRST_SAFE_TICK, job.start - LEAD);
			const near = tick >= target && tick <= target + ARRIVAL_WINDOW;
			if (near || (jumped && tick >= target && tick < job.start)) {
				run(job.prepare);
				aim(job);
				go('aiming');
			} else if (jumped && tick >= job.start) {
				retry(job, 'hedef tick kacti');
			} else if (elapsed() > SEEK_MS) {
				retry(job, 'demo_gototick yanit vermedi');
			}
		},

		aiming(tick, job) {
			if (tick >= job.start - PAUSE_BEFORE) {
				mirv.exec('demo_pause');
				go('settling');
			} else if (!onTarget(job) && Date.now() - lastAim > 150) {
				aim(job);
			}
		},

		settling(tick, job) {
			if (elapsed() < SETTLE_MS) return;
			const correct = onTarget(job);
			mirv.exec('demo_resume');
			if (correct) {
				go('starting');
			} else {
				const seen = spectated();
				retry(job, `kamera yanlis oyuncuda (${seen ? seen.steamId : 'yok'})`);
			}
		},

		starting(tick, job) {
			if (tick < job.start) return;
			mirv.exec('mirv_streams record start');
			log(`KAYIT ${index + 1}/${JOBS.jobs.length} ${job.label} tick=${tick}`);
			go('recording');
		},

		recording(tick, job) {
			if (tick < job.end) return;
			mirv.exec('mirv_streams record end');
			go('closing');
		},

		closing() {
			if (elapsed() >= CLOSE_MS) nextJob();
		},

		done() {},
	};

	mirv.events.clientFrameStageNotify.on(ID, (e) => {
		if (e.curStage !== FRAME_START || !e.isBefore || state === 'done') return;
		try {
			const playing = mirv.isPlayingDemo();
			const raw = playing ? mirv.getDemoTick() : undefined;
			const tick = raw === undefined ? null : raw;
			if (tick === null && state !== 'boot' && state !== 'loading') {
				goneSince = goneSince ?? Date.now();
				if (Date.now() - goneSince > DEMO_GONE_MS) quit(`HATA demo kapandi (${state})`);
				return;
			}
			goneSince = null;
			if (tick !== null && previousTick !== null) {
				if (tick < previousTick || tick > previousTick + ARRIVAL_WINDOW) jumped = true;
			}
			previousTick = tick;
			states[state](tick, JOBS.jobs[index]);
		} catch (error) {
			quit(`HATA betik: ${error}`);
		}
	});
}
