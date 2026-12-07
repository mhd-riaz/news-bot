import { useRef, useState } from "react";
import { ApiError, requestJSON } from "../api";
import { TOPIC_NAMES } from "../reader/constants";
import { errorMessage, isRecord } from "../reader/normalise";
import { useReader } from "./context";
import { useModal } from "./modal";

// Model insights: what newsrec.insights measured when this snapshot was built.
// Everything here is read-only analysis; nothing is sent back to the ranker.

type Json = Record<string, unknown>;

const rec = (value: unknown): Json => (isRecord(value) ? value : {});
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const num = (value: unknown): number | null =>
	typeof value === "number" && Number.isFinite(value) ? value : null;
const text = (value: unknown): string =>
	typeof value === "string" ? value : "";
const fixed = (value: unknown, digits = 3): string => {
	const n = num(value);
	return n === null ? "–" : n.toFixed(digits);
};
const percent = (value: unknown): string => {
	const n = num(value);
	return n === null ? "–" : `${Math.round(n * 1000) / 10}%`;
};

// Evenly spaced hues: enough contrast for up to about 16 groups.
const colour = (index: number, count: number): string =>
	`hsl(${Math.round((index * 360) / Math.max(count, 1))} 62% 48%)`;

interface Loaded {
	status: "idle" | "loading" | "ready" | "error";
	insights: Json;
	map: Json;
	message: string;
}

interface Mark {
	x: number;
	label: string;
}

function LineChart({
	title,
	points,
	marks,
	digits,
}: {
	title: string;
	points: [number, number][];
	marks: Mark[];
	digits: number;
}) {
	if (points.length < 2) return null;
	const [W, H, left, right, top, bottom] = [340, 180, 52, 14, 16, 34];
	const xs = points.map((point) => point[0]);
	const ys = points.map((point) => point[1]);
	const [x0, x1, y0, y1] = [
		Math.min(...xs),
		Math.max(...xs),
		Math.min(...ys),
		Math.max(...ys),
	];
	const sx = (x: number) =>
		left + ((x - x0) / (x1 - x0 || 1)) * (W - left - right);
	const sy = (y: number) =>
		top + (1 - (y - y0) / (y1 - y0 || 1)) * (H - top - bottom);
	const path = points
		.map(
			(point, i) =>
				`${i ? "L" : "M"}${sx(point[0]).toFixed(1)},${sy(point[1]).toFixed(1)}`,
		)
		.join("");
	return (
		<figure className="chart">
			<svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title}>
				<title>{title}</title>
				<line
					className="chart-axis"
					x1={left}
					x2={W - right}
					y1={H - bottom}
					y2={H - bottom}
				/>
				<line
					className="chart-axis"
					x1={left}
					x2={left}
					y1={top}
					y2={H - bottom}
				/>
				{marks.map((mark) => (
					<g key={mark.label}>
						<line
							className="chart-mark"
							x1={sx(mark.x)}
							x2={sx(mark.x)}
							y1={top}
							y2={H - bottom}
						/>
						<text className="chart-mark-label" x={sx(mark.x) + 4} y={top + 10}>
							{mark.label}
						</text>
					</g>
				))}
				<path className="chart-line" d={path} />
				{points.map((point) => (
					<circle
						key={point[0]}
						className="chart-dot"
						cx={sx(point[0])}
						cy={sy(point[1])}
						r={3}
					/>
				))}
				{points.map((point) => (
					<text
						key={`x${point[0]}`}
						className="chart-tick"
						x={sx(point[0])}
						y={H - bottom + 16}
						textAnchor="middle"
					>
						{point[0]}
					</text>
				))}
				<text
					className="chart-tick"
					x={left - 6}
					y={sy(y1) + 4}
					textAnchor="end"
				>
					{y1.toFixed(digits)}
				</text>
				<text
					className="chart-tick"
					x={left - 6}
					y={sy(y0) + 4}
					textAnchor="end"
				>
					{y0.toFixed(digits)}
				</text>
			</svg>
			<figcaption>{title}</figcaption>
		</figure>
	);
}

function Bar({
	label,
	value,
	best,
}: {
	label: string;
	value: unknown;
	best: number;
}) {
	const n = num(value) ?? 0;
	return (
		<div className="bar-row">
			<span className="bar-label">{label}</span>
			<span className="bar-track">
				<span
					className="bar-fill"
					style={{ width: `${best ? Math.max(2, (n / best) * 100) : 0}%` }}
				/>
			</span>
			<span className="bar-value">{fixed(value)}</span>
		</div>
	);
}

function ChoosingK({ k }: { k: Json }) {
	const sweep = list(k.sweep).map(rec);
	const chosen = num(k.chosen_k) ?? 0;
	const elbow = num(k.elbow_k) ?? 0;
	const marks = [{ x: chosen, label: `chosen k = ${chosen}` }];
	return (
		<section className="insight" aria-labelledby="insight-k">
			<h3 className="insight-title" id="insight-k">
				Choosing k for the threads
			</h3>
			<p className="insight-lede">
				{`K-Means was fitted for k = ${num(sweep[0]?.k) ?? "?"} to ${num(sweep.at(-1)?.k) ?? "?"}. Rule: ${text(k.rule)}. WCSS elbow: k = ${elbow}.`}
			</p>
			<div className="chart-pair">
				<LineChart
					title="WCSS (inertia) by k: look for the elbow"
					points={sweep.map((row) => [num(row.k) ?? 0, num(row.wcss) ?? 0])}
					marks={
						elbow === chosen ? marks : [...marks, { x: elbow, label: "elbow" }]
					}
					digits={0}
				/>
				<LineChart
					title="Silhouette score by k: higher is better"
					points={sweep.map((row) => [
						num(row.k) ?? 0,
						num(row.silhouette) ?? 0,
					])}
					marks={marks}
					digits={3}
				/>
			</div>
		</section>
	);
}

function Clustering({ clustering }: { clustering: Json }) {
	const methods = list(clustering.methods).map(rec);
	const agreement = rec(clustering.threads_vs_topics);
	return (
		<section className="insight" aria-labelledby="insight-clustering">
			<h3 className="insight-title" id="insight-clustering">
				K-Means, agglomerative and DBSCAN
			</h3>
			<p className="insight-lede">
				{`All four ran on the same ${num(clustering.sample) ?? "?"} stories (${text(clustering.space)}). DBSCAN's eps came from the ${text(clustering.eps_rule)}. ARI and NMI compare each grouping with the supervised classifier's topics.`}
			</p>
			<div className="insight-table">
				<table>
					<thead>
						<tr>
							<th>Method</th>
							<th>Groups</th>
							<th>Noise</th>
							<th>Silhouette</th>
							<th>Davies–Bouldin</th>
							<th>ARI</th>
							<th>NMI</th>
							<th>Seconds</th>
						</tr>
					</thead>
					<tbody>
						{methods.map((row) => (
							<tr key={text(row.name)}>
								<td>{text(row.name)}</td>
								<td>{num(row.clusters) ?? "–"}</td>
								<td>{percent(row.noise_share)}</td>
								<td>{fixed(row.silhouette)}</td>
								<td>{fixed(row.davies_bouldin, 2)}</td>
								<td>{fixed(row.ari)}</td>
								<td>{fixed(row.nmi)}</td>
								<td>{fixed(row.seconds, 2)}</td>
							</tr>
						))}
					</tbody>
				</table>
			</div>
			{num(agreement.ari) !== null ? (
				<p className="fine-print">
					{`Served threads against classifier topics, whole snapshot: ARI ${fixed(agreement.ari)}, NMI ${fixed(agreement.nmi)}.`}
				</p>
			) : null}
		</section>
	);
}

interface Point {
	id: string;
	title: string;
	thread: string;
	topic: string;
	pca: [number, number];
	tsne: [number, number];
}

function pair(value: unknown): [number, number] {
	const values = list(value);
	return [num(values[0]) ?? 0, num(values[1]) ?? 0];
}

function ThreadMap({ map }: { map: Json }) {
	const { state } = useReader();
	const [layout, setLayout] = useState<"tsne" | "pca">("tsne");
	const [by, setBy] = useState<"thread" | "topic">("thread");
	const points: Point[] = list(map.points)
		.map(rec)
		.map((raw) => ({
			id: text(raw.id),
			title: text(raw.title),
			thread: text(raw.thread),
			topic: text(raw.topic),
			pca: pair(raw.pca),
			tsne: pair(raw.tsne),
		}))
		.filter((point) => point.id);
	if (!points.length) return null;
	const threads = new Map(
		state.facts.topics.map((topic) => [topic.id, topic.label]),
	);
	const name = (point: Point) =>
		by === "thread"
			? threads.get(point.thread) || `Thread ${point.thread}`
			: TOPIC_NAMES[point.topic] || "No topic";
	const keys = [...new Set(points.map(name))].sort();
	const hues = new Map(keys.map((key, i) => [key, colour(i, keys.length)]));
	const [W, H, pad] = [640, 440, 12];
	return (
		<section className="insight" aria-labelledby="insight-map">
			<h3 className="insight-title" id="insight-map">
				Thread map
			</h3>
			<p className="insight-lede">
				{`${points.length} stories placed by ${layout === "tsne" ? "t-SNE" : "PCA"} from their 64-number autoencoder vectors. The first two PCA components keep ${percent(map.pca_variance_2d)} of the variance; t-SNE keeps neighbours together but distances between groups mean little.`}
			</p>
			<div className="map-controls">
				<fieldset className="segmented" aria-label="Projection">
					{(["tsne", "pca"] as const).map((value) => (
						<button
							key={value}
							type="button"
							className="segment"
							aria-pressed={layout === value}
							onClick={() => setLayout(value)}
						>
							{value === "tsne" ? "t-SNE" : "PCA"}
						</button>
					))}
				</fieldset>
				<fieldset className="segmented" aria-label="Colour by">
					{(["thread", "topic"] as const).map((value) => (
						<button
							key={value}
							type="button"
							className="segment"
							aria-pressed={by === value}
							onClick={() => setBy(value)}
						>
							{value === "thread"
								? "Unsupervised threads"
								: "Classifier topics"}
						</button>
					))}
				</fieldset>
			</div>
			<svg
				className="thread-map"
				viewBox={`0 0 ${W} ${H}`}
				role="img"
				aria-label="Scatter plot of stories coloured by group"
			>
				<title>Thread map</title>
				{points.map((point) => {
					const [x, y] = point[layout];
					return (
						<circle
							key={point.id}
							cx={pad + x * (W - 2 * pad)}
							cy={pad + (1 - y) * (H - 2 * pad)}
							r={3.2}
							fill={hues.get(name(point))}
						>
							<title>{`${point.title} · ${name(point)}`}</title>
						</circle>
					);
				})}
			</svg>
			<ul className="map-legend">
				{keys.map((key) => (
					<li key={key}>
						<span
							className="map-swatch"
							style={{ background: hues.get(key) }}
						/>
						{key}
					</li>
				))}
			</ul>
		</section>
	);
}

function Distances({ metrics }: { metrics: Json }) {
	const spaces = Object.entries(rec(metrics.spaces));
	if (!spaces.length) return null;
	return (
		<section className="insight" aria-labelledby="insight-metrics">
			<h3 className="insight-title" id="insight-metrics">
				Cosine, Euclidean, Manhattan and Minkowski
			</h3>
			<p className="insight-lede">
				{`For ${num(metrics.queries) ?? "?"} stories, how often do their 5 nearest neighbours share the classifier's topic? On unit-length vectors cosine and Euclidean give the same order, so their scores match.`}
			</p>
			<div className="chart-pair">
				{spaces.map(([space, rows]) => {
					const values = list(rows).map(rec);
					const best = Math.max(
						...values.map((row) => num(row.same_topic_at_5) ?? 0),
					);
					return (
						<div key={space} className="bars">
							<h4 className="insight-subtitle">{space}</h4>
							{values.map((row) => (
								<Bar
									key={text(row.metric)}
									label={text(row.metric)}
									value={row.same_topic_at_5}
									best={best}
								/>
							))}
						</div>
					);
				})}
			</div>
		</section>
	);
}

function Recommenders({ recommenders }: { recommenders: Json }) {
	const methods = list(recommenders.methods).map(rec);
	if (!methods.length) return null;
	const best = Math.max(...methods.map((row) => num(row.hit_rate) ?? 0));
	return (
		<section className="insight" aria-labelledby="insight-recommenders">
			<h3 className="insight-title" id="insight-recommenders">
				Popularity, content-based and collaborative
			</h3>
			<p className="insight-lede">
				{`${num(recommenders.readers) ?? "?"} simulated readers each hid 20% of their likes. Hit rate: the share of ${num(recommenders.evaluated) ?? "?"} test readers with a hidden like in the top ${num(recommenders.top_n) ?? 10}. ${text(recommenders.note)}`}
			</p>
			<div className="bars">
				{methods.map((row) => (
					<Bar
						key={text(row.name)}
						label={text(row.name)}
						value={row.hit_rate}
						best={best}
					/>
				))}
			</div>
		</section>
	);
}

function Popularity({ popularity }: { popularity: Json }) {
	const top = list(popularity.top).map(rec);
	if (!top.length) return null;
	return (
		<section className="insight" aria-labelledby="insight-popular">
			<h3 className="insight-title" id="insight-popular">
				Most covered stories
			</h3>
			<p className="insight-lede">
				{`Popularity counts ${text(popularity.rule)}. ${percent(popularity.single_outlet_share)} of stories were carried by one outlet only.`}
			</p>
			<ol className="insight-list">
				{top.map((row) => (
					<li key={text(row.id)}>
						<span className="insight-count">{`${num(row.outlets) ?? "?"} outlets`}</span>
						{text(row.title)}
					</li>
				))}
			</ol>
		</section>
	);
}

function Rules({ rules }: { rules: Json }) {
	const found = list(rules.rules).map(rec).slice(0, 24);
	const sizes = Object.entries(rec(rules.itemsets))
		.map(([size, count]) => `${num(count) ?? 0} of size ${size}`)
		.join(", ");
	return (
		<section className="insight" aria-labelledby="insight-rules">
			<h3 className="insight-title" id="insight-rules">
				Related topics: association rules
			</h3>
			<p className="insight-lede">
				{`Baskets: ${text(rules.basket_rule)}, ${num(rules.baskets) ?? "?"} in all. Minimum support ${percent(rules.min_support)}. Frequent itemsets: ${sizes || "none"}. Apriori took ${fixed(rules.apriori_seconds)} s and FP-Growth ${fixed(rules.fpgrowth_seconds)} s, finding the same itemsets.`}
			</p>
			{found.length ? (
				<ul className="rule-list">
					{found.map((rule) => {
						const left = list(rule.antecedent).map(text).join(" + ");
						const right = list(rule.consequent).map(text).join(" + ");
						return (
							<li key={`${left}>${right}`}>
								<span className="rule-terms">{`${left} → ${right}`}</span>
								<span className="rule-stats">
									{`confidence ${percent(rule.confidence)} · lift ${fixed(rule.lift, 1)}`}
								</span>
							</li>
						);
					})}
				</ul>
			) : (
				<p className="fine-print">
					No rule passed the confidence and lift thresholds.
				</p>
			)}
		</section>
	);
}

export function Insights() {
	const [open, setOpen] = useState(false);
	const [loaded, setLoaded] = useState<Loaded>({
		status: "idle",
		insights: {},
		map: {},
		message: "",
	});
	const pending = useRef<AbortController | null>(null);
	const ref = useModal(open);

	const load = () => {
		pending.current?.abort();
		const controller = new AbortController();
		pending.current = controller;
		setLoaded((current) => ({ ...current, status: "loading", message: "" }));
		Promise.all([
			requestJSON("/api/v1/recommendations/insights", controller),
			requestJSON("/api/v1/recommendations/map", controller).catch(() => ({})),
		]).then(
			([insights, map]) => {
				if (pending.current !== controller) return;
				setLoaded({
					status: "ready",
					insights: rec(insights),
					map: rec(map),
					message: "",
				});
			},
			(error: unknown) => {
				if (pending.current !== controller) return;
				setLoaded({
					status: "error",
					insights: {},
					map: {},
					message:
						error instanceof ApiError && error.status === 404
							? "This snapshot was built before model insights existed. Run ./run.sh refresh to build a new one."
							: errorMessage(error) ||
								"Model insights could not be loaded. Please retry.",
				});
			},
		);
	};

	const { insights, map } = loaded;
	return (
		<>
			<button
				id="open-insights"
				className="nav-button"
				type="button"
				onClick={() => {
					setOpen(true);
					if (loaded.status !== "ready" && loaded.status !== "loading") load();
				}}
			>
				Model insights
			</button>
			<dialog
				id="insights-dialog"
				ref={ref}
				className="insights-dialog"
				aria-labelledby="insights-heading"
				onClose={() => setOpen(false)}
			>
				<div className="dialog-heading">
					<p className="eyebrow">Unsupervised learning on this snapshot</p>
					<button
						className="close-button"
						type="button"
						aria-label="Close model insights"
						onClick={() => setOpen(false)}
					>
						×
					</button>
				</div>
				<h2 id="insights-heading">Model insights</h2>
				<p className="dialog-copy">
					Measured when the snapshot was built. Topics come from the separate
					supervised classifier and are used here only to check the unsupervised
					results, never to train them.
				</p>
				{loaded.status === "loading" ? (
					<p className="insight-status" role="status">
						Loading model insights…
					</p>
				) : null}
				{loaded.status === "error" ? (
					<p className="notice" role="alert">
						{loaded.message}
					</p>
				) : null}
				{loaded.status === "ready" ? (
					<div className="insight-body">
						<ChoosingK k={rec(insights.k)} />
						<ThreadMap map={map} />
						<Clustering clustering={rec(insights.clustering)} />
						<Distances metrics={rec(insights.metrics)} />
						<Recommenders recommenders={rec(insights.recommenders)} />
						<Popularity popularity={rec(insights.popularity)} />
						<Rules rules={rec(insights.rules)} />
					</div>
				) : null}
			</dialog>
		</>
	);
}
