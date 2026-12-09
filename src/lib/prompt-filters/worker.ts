import type { FileDeltaEdit, FilterMatch, PromptFilters, Range } from './matcher';

type Input = { text: string; protectedRanges?: Range[]; file?: boolean };
type Result = { matches?: FilterMatch[]; edits?: FileDeltaEdit[] };

export class PromptFilterWorker {
	private worker: Worker | undefined;
	private id = 0;
	private tail: Promise<unknown> = Promise.resolve();
	private cancel?: () => void;
	private disposed = false;

	scan(settings: PromptFilters, inputs: Input[], isCurrent = () => true): Promise<Result[]> {
		const job = this.tail.then(() => {
			if (this.disposed || !isCurrent()) throw new Error('cancelled');
			return this.run(settings, inputs);
		});
		this.tail = job.catch(() => {});
		return job;
	}

	private run(settings: PromptFilters, inputs: Input[]): Promise<Result[]> {
		return new Promise((resolve, reject) => {
			const cold = !this.worker;
			const worker = (this.worker ??= new Worker(new URL('./matcher.worker.ts', import.meta.url), {
				type: 'module'
			}));
			const id = ++this.id;
			const cleanup = () => {
				clearTimeout(timer);
				worker.onmessage = null;
				worker.onerror = null;
				worker.onmessageerror = null;
				this.cancel = undefined;
			};
			const fail = (error: string) => {
				cleanup();
				worker.terminate();
				this.worker = undefined;
				reject(new Error(error));
			};
			const timer = setTimeout(() => fail('timeout'), cold ? 1500 : 500);
			this.cancel = () => fail('cancelled');
			worker.onmessage = ({ data }) => {
				if (data.id !== id) return;
				if (data.error) return fail(data.error);
				cleanup();
				resolve(data.results);
			};
			worker.onerror = worker.onmessageerror = () => fail('unavailable');
			try {
				worker.postMessage({ id, settings, inputs });
			} catch {
				fail('unavailable');
			}
		});
	}

	destroy() {
		this.disposed = true;
		this.cancel?.();
		this.worker?.terminate();
		this.worker = undefined;
	}
}
