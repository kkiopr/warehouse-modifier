import {
  useEffect,
  useRef,
  useState,
  type DragEvent,
  type FormEvent,
  type PointerEvent,
  type ReactNode,
} from 'react'
import {
  ApiError,
  API_DISPLAY,
  createSyntheticLayout,
  getHealth,
  importWarehouseLayout,
  parseScenario,
  runOptimization,
} from './api'
import LayoutCard from './components/LayoutCard'
import ResultCard from './components/ResultCard'
import {
  describeDelta,
  formatNumber,
  formatPct,
  layoutImportSummaryText,
  layoutSummary,
} from './format'
import type {
  DemandDelta,
  LayoutImportResponse,
  OptimizeResponse,
  ScenarioParseResponse,
  WarehouseLayout,
} from './types'

const TOPICS = [
  {
    match: /pick|travel|speed|route|order fulfillment/i,
    answer:
      'Start by measuring how far pickers walk per order. Then move your fastest-selling SKUs closer to packing and place items that are often ordered together in nearby slots.\n\nPilot the change in one zone before rolling it out. Compare travel distance, lines picked per hour, and error rates before and after.\n\nAre you mostly picking single items, cases, or full pallets?',
  },
  {
    match: /storage|space|capacity|rack|vertical|expand/i,
    answer:
      'Start with the space you already have. Look for partially filled locations you can consolidate, and check whether you’re using the full height of each storage bay.\n\nAdjust slot sizes to match what you store: smaller locations for individual items and larger ones for case stock. Keep aisles, exits, and required clearances unchanged unless a qualified planner reviews the change.\n\nWhat type of storage do you use today: pallet racks, shelves, or bins?',
  },
  {
    match: /layout|design|flow|zone|floor|receiving/i,
    answer:
      'Map the path a typical order takes, from receiving to storage, picking, packing, and shipping. Arrange those zones in that order where you can, so people and goods don’t have to double back.\n\nKeep fast-moving stock near packing and leave room near the docks for staging at peak times. Sketch two layouts and compare walking distances and congestion points before moving anything.\n\nWhere are your receiving and shipping doors today?',
  },
  {
    match: /inventory|stock|count|accuracy|sku/i,
    answer:
      'Start with a cycle count of your fastest-moving items and the locations with the most discrepancies. When a count is off, trace the last movement to see whether the issue started at receiving, replenishment, or picking.\n\nTrack discrepancy rates by location for a few weeks. That will help you tell whether you need to fix a process or simply count a little more often.\n\nIs your main issue missing stock, inaccurate counts, or too much inventory?',
  },
]

const DEMO_REQUEST = {
  n_aisles: 16,
  slots_per_aisle: 25,
  n_skus: 300,
  n_cats: 8,
  pitch: 3.0,
  seed: 0,
  base_orders: 4000,
  capacity_down: 0,
  name: 'demo',
}

const ALLOWED_IMPORT_EXTENSIONS = ['.csv', '.json']
const IMPORT_ACCEPT = '.csv,.json,text/csv,application/json'

const CSV_TEMPLATE = `# name: Example warehouse
# n_aisles: 4
# slots_per_aisle: 5
# pitch: 3.0
# layout_type: comb
# inactive_slots: 19
# Aisles are 1-based by default; use "# aisle_base: 0" for 0-based files.
aisle,depth,sku,category
1,1,SKU-101,0
1,2,SKU-102,0
2,1,SKU-103,1
2,3,SKU-104,1
3,1,SKU-105,2
3,4,SKU-106,2
4,2,SKU-107,3
`

const JSON_TEMPLATE = JSON.stringify(
  {
    name: 'Example warehouse',
    n_aisles: 4,
    slots_per_aisle: 5,
    pitch: 3.0,
    layout_type: 'comb',
    inactive_slots: [19],
    slots: [
      { aisle: 1, depth: 1, sku: 'SKU-101', category: 0 },
      { aisle: 1, depth: 2, sku: 'SKU-102', category: 0 },
      { aisle: 2, depth: 1, sku: 'SKU-103', category: 1 },
      { aisle: 2, depth: 3, sku: 'SKU-104', category: 1 },
      { aisle: 3, depth: 1, sku: 'SKU-105', category: 2 },
      { aisle: 3, depth: 4, sku: 'SKU-106', category: 2 },
      { aisle: 4, depth: 2, sku: 'SKU-107', category: 3 },
    ],
  },
  null,
  2,
)

const QUICK_PROMPTS = [
  'categories 0 and 1 x3',
  'all SKUs +50%',
  'How do I improve picking routes?',
]

type MessagePayload =
  | { kind: 'layout'; report: LayoutImportResponse }
  | { kind: 'result'; result: OptimizeResponse }

type Message = {
  id: number
  role: 'user' | 'assistant'
  text: string
  loading?: boolean
  payload?: MessagePayload
}

type BusyState = 'boot' | 'import' | 'optimize' | 'parse' | null
type ConnectionState = 'connecting' | 'online' | 'offline'

type ReplyContext = {
  layout: WarehouseLayout | null
  deltas: DemandDelta[]
  lastResult: OptimizeResponse | null
  unresolved: string[]
}

type IconName = 'box' | 'send' | 'plus' | 'stop' | 'file'

function Icon({ name, className = 'size-4' }: { name: IconName; className?: string }) {
  const paths: Record<IconName, ReactNode> = {
    box: (
      <>
        <path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z" />
        <path d="m4 7.5 8 4.5 8-4.5M12 12v9m-4-15.75 8 4.5" />
      </>
    ),
    send: <path d="M12 19V5m-6 6 6-6 6 6" />,
    plus: <path d="M12 5v14M5 12h14" />,
    stop: <rect x="7" y="7" width="10" height="10" rx="1" fill="currentColor" stroke="none" />,
    file: (
      <>
        <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z" />
        <path d="M14 3v5h5M8 13h8M8 17h5" />
      </>
    ),
  }
  return (
    <svg
      aria-hidden="true"
      className={className}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {paths[name]}
    </svg>
  )
}

function errorText(error: unknown): string {
  if (error instanceof ApiError) return error.detail || error.message
  if (error instanceof Error) return error.message
  return 'Something went wrong.'
}

function replyFor(question: string, ctx: ReplyContext): string {
  const q = question.toLowerCase()

  if (/upload|import|csv|json|screenshot|extract|wms|picture|image|file/.test(q)) {
    return 'Use the file button next to the message box (or drag a CSV or JSON file onto the page) to upload a warehouse layout export. CSV columns: aisle, depth, sku, and optional category. I’ll validate the layout, show a reading summary, and run baseline optimization right away. You can then describe a demand shift to rerun.'
  }

  if (ctx.lastResult && /why|explain|what changed|result|last run|how much|improve/.test(q)) {
    const best = ctx.lastResult.results.find(r => r.solver === ctx.lastResult?.best_solver)
    const before = ctx.lastResult.baselines.snapshot
    return `Last run used ${ctx.lastResult.best_solver.toUpperCase()}: ${best?.moves ?? 0} SKUs moved (cap K=${ctx.lastResult.math.k_eff}) and held-out travel ${formatNumber(best?.travel ?? null, 0)} (${formatPct(best?.travel_vs_reference_pct)} vs ${before?.feasible ? 'snapshot' : 'forced-only init'}).\n\nMoves are concentrated on the highest-demand SKUs, pulling them closer to the front cross aisle and co-locating frequently co-picked items. The After map highlights every moved SKU in gold; expand “Math & constraints” in the result card for the proxy and exact travel formulas.`
  }

  const topic = TOPICS.find(({ match }) => match.test(question))
  if (topic) {
    if (ctx.layout) {
      return `${topic.answer}\n\nIn this workspace I can test that directly: ${layoutSummary(ctx.layout)}${ctx.deltas.length ? `, active scenario ${ctx.deltas.map(d => describeDelta(d, ctx.layout)).join(', ')}` : ', baseline demand'}. Describe a demand shift like “category 0 x3” to see the optimizer’s slotting recommendation.`
    }
    return topic.answer
  }

  if (ctx.layout) {
    const scenario = ctx.deltas.length
      ? ctx.deltas.map(d => describeDelta(d, ctx.layout)).join(', ')
      : 'baseline demand'
    return `Current workspace: ${layoutSummary(ctx.layout)} (${scenario}).\n\nYou can:\n• Upload a CSV or JSON layout export with the file button.\n• Describe a demand shift, e.g. “categories 0 and 1 x3” or “SKU-012 x2”.\n• Say “optimize” to re-run with the current scenario.\n• Ask about picking routes, storage capacity, or warehouse layout.`
  }

  if (/^(what about|why|yes|no|how|we|our|mostly|it|can you|tell me|single|cases|pallets|\d)/i.test(question)) {
    return 'Let’s turn that into a small pilot. Pick one area or shift, record how it works today, then change one thing at a time so you can see what made a difference.\n\nTrack the same measure before and after, such as minutes per order, usable storage locations, or inventory discrepancies. What would be the simplest measure for your team to track?'
  }
  return 'I can help you think through warehouse layouts, picking routes, storage capacity, or inventory accuracy.\n\nTell me a little about your space and what you’d like to improve. For example: “We’re running out of pallet positions near shipping.” Then we can explore a practical first step.'
}

function downloadTextFile(filename: string, text: string, mime: string) {
  const blob = new Blob([text], { type: mime })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}

export default function App() {
  const [logoFailed, setLogoFailed] = useState(false)
  const [draft, setDraft] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [streaming, setStreaming] = useState(false)
  const [announcement, setAnnouncement] = useState('')
  const [connection, setConnection] = useState<ConnectionState>('connecting')
  const [backendVersion, setBackendVersion] = useState('')
  const [layout, setLayout] = useState<WarehouseLayout | null>(null)
  const [layoutSource, setLayoutSource] = useState<'demo' | 'imported' | null>(null)
  const [deltas, setDeltas] = useState<DemandDelta[]>([])
  const [scenarioText, setScenarioText] = useState('')
  const [lastResult, setLastResult] = useState<OptimizeResponse | null>(null)
  const [busy, setBusy] = useState<BusyState>('boot')
  const [dragging, setDragging] = useState(false)

  const timer = useRef<number | undefined>(undefined)
  const input = useRef<HTMLTextAreaElement>(null)
  const end = useRef<HTMLDivElement>(null)
  const pointerRing = useRef<HTMLDivElement>(null)
  const headline = useRef<HTMLHeadingElement>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const idRef = useRef(0)

  const working = busy !== null || streaming

  useEffect(() => () => window.clearInterval(timer.current), [])

  useEffect(() => {
    end.current?.scrollIntoView({ block: 'nearest' })
  }, [messages])

  // Connect to the FastAPI backend and load a demo warehouse on startup.
  useEffect(() => {
    let cancelled = false
    async function boot() {
      try {
        const health = await getHealth()
        if (cancelled) return
        setConnection('online')
        setBackendVersion(health.version ?? '')
        const demo = await createSyntheticLayout(DEMO_REQUEST)
        if (cancelled) return
        setLayout(demo)
        setLayoutSource('demo')
        setAnnouncement('Connected to backend. Demo warehouse loaded.')
      } catch (error) {
        if (cancelled) return
        setConnection('offline')
        setAnnouncement(errorText(error))
      } finally {
        if (!cancelled) setBusy(null)
      }
    }
    void boot()
    return () => {
      cancelled = true
    }
  }, [])

  function pushMessage(message: Omit<Message, 'id'>): number {
    const id = ++idRef.current
    setMessages(current => [...current, { ...message, id }])
    return id
  }

  function patchMessage(id: number, patch: Partial<Message>) {
    setMessages(current => current.map(m => (m.id === id ? { ...m, ...patch } : m)))
  }

  function stop() {
    window.clearInterval(timer.current)
    timer.current = undefined
    setStreaming(false)
    setMessages(current =>
      current.at(-1)?.role === 'assistant' && current.at(-1)?.text === ''
        ? current.slice(0, -1)
        : current,
    )
    setAnnouncement('Reply stopped.')
    input.current?.focus()
  }

  function streamReply(answer: string) {
    const id = ++idRef.current
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    setMessages(current => [
      ...current,
      { id, role: 'assistant', text: reduceMotion ? answer : '' },
    ])
    input.current?.focus({ preventScroll: true })
    if (reduceMotion) {
      setAnnouncement(answer)
      return
    }
    setStreaming(true)
    setAnnouncement('Synkrato is replying.')
    const tokens = answer.match(/\S+\s*/g) ?? [answer]
    let cursor = 0
    timer.current = window.setInterval(() => {
      cursor += 2
      const text = tokens.slice(0, cursor).join('')
      setMessages(current => current.map(m => (m.id === id ? { ...m, text } : m)))
      if (cursor >= tokens.length) {
        window.clearInterval(timer.current)
        timer.current = undefined
        setStreaming(false)
        setAnnouncement(answer)
      }
    }, 30)
  }

  function resetChat() {
    window.clearInterval(timer.current)
    timer.current = undefined
    setStreaming(false)
    setMessages([])
    setDraft('')
    setDeltas([])
    setScenarioText('')
    setLastResult(null)
    setAnnouncement('New chat started.')
    input.current?.focus()
  }

  function clearScenario() {
    setDeltas([])
    setScenarioText('')
    setLastResult(null)
    setAnnouncement('Demand scenario cleared.')
  }

  function resetPointer() {
    if (pointerRing.current) pointerRing.current.style.visibility = 'hidden'
    headline.current?.querySelectorAll<HTMLElement>('[data-nudge]').forEach(word => {
      word.style.removeProperty('--nudge-x')
      word.style.removeProperty('--nudge-y')
    })
  }

  function movePointer({ pointerType, clientX, clientY }: PointerEvent<HTMLDivElement>) {
    if (pointerType !== 'mouse' || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      resetPointer()
      return
    }

    const ring = pointerRing.current
    if (ring) {
      ring.style.visibility = 'visible'
      ring.style.transform = `translate3d(${clientX - 9}px, ${clientY - 9}px, 0)`
    }

    headline.current?.querySelectorAll<HTMLElement>('[data-nudge]').forEach(word => {
      const bounds = word.getBoundingClientRect()
      const distance = Math.hypot(
        Math.max(bounds.left - clientX, clientX - bounds.right, 0),
        Math.max(bounds.top - clientY, clientY - bounds.bottom, 0),
      )
      const strength = 12 * Math.max(0, 1 - distance / 56)
      const angle = Math.atan2(
        (bounds.top + bounds.bottom) / 2 - clientY,
        (bounds.left + bounds.right) / 2 - clientX,
      )
      word.style.setProperty('--nudge-x', `${Math.cos(angle) * strength}px`)
      word.style.setProperty('--nudge-y', `${Math.sin(angle) * strength}px`)
    })
  }

  async function reloadDemo(asCommand: boolean) {
    if (busy || streaming) return
    setBusy('boot')
    const messageId = asCommand
      ? pushMessage({ role: 'assistant', text: '', loading: true })
      : null
    try {
      const demo = await createSyntheticLayout(DEMO_REQUEST)
      setConnection('online')
      setLayout(demo)
      setLayoutSource('demo')
      setDeltas([])
      setScenarioText('')
      setLastResult(null)
      const text = `Demo warehouse loaded: ${layoutSummary(demo)}. Ready for a demand shift.`
      if (messageId !== null) {
        patchMessage(messageId, { loading: false, text })
      } else {
        setAnnouncement(text)
      }
      input.current?.focus({ preventScroll: true })
    } catch (error) {
      const text = `Could not reload the demo warehouse: ${errorText(error)}`
      if (messageId !== null) patchMessage(messageId, { loading: false, text })
      setAnnouncement(text)
    } finally {
      setBusy(null)
    }
  }

  async function handleImport(rawFile: File) {
    if (busy || streaming) return
    const lowerName = rawFile.name.toLowerCase()
    if (!ALLOWED_IMPORT_EXTENSIONS.some(ext => lowerName.endsWith(ext))) {
      pushMessage({ role: 'user', text: `Uploaded file: ${rawFile.name}` })
      pushMessage({
        role: 'assistant',
        text: 'That file type is not supported. Upload a .csv or .json warehouse layout export (CSV columns: aisle, depth, sku, optional category).',
      })
      setAnnouncement('Unsupported file type.')
      return
    }

    pushMessage({ role: 'user', text: `Uploaded layout export: ${rawFile.name}` })
    const messageId = pushMessage({
      role: 'assistant',
      text: 'Reading aisles, slots, and SKU placements from the layout export…',
      loading: true,
    })
    setBusy('import')
    setAnnouncement('Importing warehouse layout.')
    try {
      const report = await importWarehouseLayout(rawFile)
      setLayout(report.layout)
      setLayoutSource('imported')
      setDeltas([])
      setScenarioText('')
      setLastResult(null)
      const text =
        `Imported ${layoutSummary(report.layout)} from ${rawFile.name}: ${layoutImportSummaryText(report)}. ` +
        'Running baseline optimization now — describe a demand shift to rerun with different demand.'
      patchMessage(messageId, {
        loading: false,
        text,
        payload: { kind: 'layout', report },
      })
      setAnnouncement(text)
      if (fileInput.current) fileInput.current.value = ''
      await runOptimize(
        report.layout,
        [],
        `baseline demand on imported layout from ${rawFile.name}`,
        'Baseline optimization on the imported layout.',
      )
    } catch (error) {
      const text =
        error instanceof ApiError && error.status === 413
          ? 'That layout file is too large to import (max 5 MB). Your current layout is still loaded.'
          : error instanceof ApiError && error.status === 415
            ? 'That file type is not supported. Upload a .csv or .json warehouse layout export.'
            : `Could not import the layout: ${errorText(error)}`
      patchMessage(messageId, { loading: false, text })
      setAnnouncement(text)
    } finally {
      setBusy(null)
      if (fileInput.current) fileInput.current.value = ''
      input.current?.focus({ preventScroll: true })
    }
  }

  async function runOptimize(
    layoutToUse: WarehouseLayout,
    deltasToUse: DemandDelta[],
    textForRequest: string,
    preamble: string,
  ) {
    const messageId = pushMessage({
      role: 'assistant',
      text: `Running VNS + ALNS (K=60, 1.5s per solver) on ${layoutSummary(layoutToUse)}…`,
      loading: true,
    })
    setBusy('optimize')
    setAnnouncement('Optimizing warehouse layout.')
    try {
      const response = await runOptimization({
        warehouse: layoutToUse,
        scenario: {
          text: textForRequest,
          demand_deltas: deltasToUse,
          n_orders: 4000,
          seed: 10,
        },
        K: 60,
        time_limit: 1.5,
        seed: 0,
        lam: 0.3,
        solvers: ['vns', 'alns'],
        sample_routes: 3,
      })
      setLastResult(response)
      const best = response.results.find(r => r.solver === response.best_solver) ?? response.results[0]
      const snapshot = response.baselines.snapshot
      const referenceLabel = snapshot?.feasible ? 'snapshot' : 'forced-only init'
      const summary = `${response.best_solver.toUpperCase()} best: moved ${best?.moves ?? '—'} SKUs, held-out travel ${formatNumber(
        best?.travel ?? null,
        0,
      )} (${formatPct(best?.travel_vs_reference_pct)} vs ${referenceLabel}).`
      patchMessage(messageId, {
        loading: false,
        text: `${preamble}\n${summary}`,
        payload: { kind: 'result', result: response },
      })
      setAnnouncement(summary)
    } catch (error) {
      const text = `Optimization failed: ${errorText(error)}`
      patchMessage(messageId, { loading: false, text })
      setAnnouncement(text)
    } finally {
      setBusy(null)
      input.current?.focus({ preventScroll: true })
    }
  }

  async function send(value: string) {
    const question = value.trim()
    if (!question || busy || streaming) return
    setDraft('')
    pushMessage({ role: 'user', text: question })
    input.current?.focus({ preventScroll: true })

    if (connection !== 'online') {
      const offline =
        `I can’t reach the optimizer backend right now (${API_DISPLAY}). Start the API from the repo root with:\n` +
        'uvicorn backend.app.main:app --reload --port 8000\n\n' +
        replyFor(question, { layout: null, deltas: [], lastResult: null, unresolved: [] })
      streamReply(offline)
      return
    }

    const lower = question.toLowerCase()
    if (/\b(reset|reload|load)\b/.test(lower) && /\b(demo|synthetic|example)\b/.test(lower)) {
      await reloadDemo(true)
      return
    }
    if (
      /\b(clear|reset|remove|drop)\b/.test(lower) &&
      /\b(scenario|demand|deltas?)\b/.test(lower)
    ) {
      setDeltas([])
      setScenarioText('')
      setLastResult(null)
      streamReply(
        'Cleared the demand scenario. The workspace is back to baseline demand. Say “optimize” to re-run with no shifts, or describe a new demand shift.',
      )
      return
    }

    const wantsOptimize = /\b(optimi[sz]e|re-?run|recompute|solve)\b/i.test(question)

    let parsed: ScenarioParseResponse
    setBusy('parse')
    try {
      parsed = await parseScenario(question, layout)
    } catch (error) {
      setBusy(null)
      const text = `Could not parse a scenario from that message: ${errorText(error)}`
      pushMessage({ role: 'assistant', text })
      setAnnouncement(text)
      return
    }
    setBusy(null)

    const parsedDeltas = parsed.demand_deltas
    const unresolved = parsed.unresolved

    if (parsedDeltas.length > 0) {
      if (!layout) {
        setDeltas(parsedDeltas)
        setScenarioText(question)
        streamReply(
          `Parsed scenario: ${parsedDeltas
            .map(d => describeDelta(d, null))
            .join(', ')}. No warehouse layout is loaded yet — upload a CSV or JSON layout export with the file button or say “load demo” first.`,
        )
        return
      }
      setDeltas(parsedDeltas)
      setScenarioText(question)
      const note = unresolved.length ? ` Ignored: ${unresolved.join('; ')}.` : ''
      const summary = parsedDeltas.map(d => describeDelta(d, layout)).join(', ')
      await runOptimize(layout, parsedDeltas, question, `Scenario applied: ${summary}.${note}`)
      return
    }

    if (unresolved.length > 0 && !wantsOptimize) {
      streamReply(
        `I couldn’t map part of that to a demand shift: ${unresolved.join('; ')}. Try something like “categories 0 and 1 x3”, “SKU-012 x2”, or “all SKUs +50%”.`,
      )
      return
    }

    if (wantsOptimize) {
      if (!layout) {
        streamReply('I need a warehouse layout first — upload a CSV or JSON layout export with the file button or say “load demo”.')
        return
      }
      const preamble =
        deltas.length > 0
          ? `Re-running with the current scenario: ${deltas.map(d => describeDelta(d, layout)).join(', ')}.`
          : 'No demand shifts are set, so this run uses baseline demand.'
      await runOptimize(layout, deltas, scenarioText || question, preamble)
      return
    }

    streamReply(replyFor(question, { layout, deltas, lastResult, unresolved }))
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void send(draft)
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    setDragging(false)
    const file = event.dataTransfer.files?.[0]
    if (file) void handleImport(file)
  }

  const started = messages.length > 0
  const connectionLabel =
    connection === 'online'
      ? `Backend connected${backendVersion ? ` · v${backendVersion}` : ''}`
      : connection === 'offline'
        ? 'Backend offline'
        : 'Connecting…'
  const connectionTitle =
    connection === 'online'
      ? `FastAPI backend online at ${API_DISPLAY}`
      : connection === 'offline'
        ? `Cannot reach ${API_DISPLAY}. Start uvicorn backend.app.main:app --reload --port 8000`
        : `Connecting to ${API_DISPLAY}`
  const connectionDot =
    connection === 'online'
      ? 'bg-[#87e5a0]'
      : connection === 'offline'
        ? 'bg-rose-300'
        : 'bg-amber-200'
  const heroSubtitle =
    'Visualize a future before it happens. Upload a CSV or JSON layout export or describe a demand shift below.'

  return (
    <div
      className={`relative isolate flex min-h-dvh flex-col bg-ink text-[#fbf7ff] ${
        dragging ? 'outline-2 outline-offset-[-6px] outline-[#d9adff]/70' : ''
      }`}
      onPointerMove={movePointer}
      onPointerLeave={resetPointer}
      onPointerCancel={resetPointer}
      onDragOver={event => {
        if (event.dataTransfer.types.includes('Files')) {
          event.preventDefault()
          setDragging(true)
        }
      }}
      onDragLeave={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false)
      }}
      onDrop={onDrop}
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 -z-10 bg-[linear-gradient(#d8b4fe08_1px,transparent_1px),linear-gradient(90deg,#d8b4fe08_1px,transparent_1px)] bg-size-[40px_40px]"
      />
      <div
        ref={pointerRing}
        aria-hidden="true"
        className="pointer-events-none invisible fixed top-0 left-0 z-50 size-[18px] rounded-full border border-[#c490f7] motion-reduce:hidden"
      />

      <header className="flex min-h-[72px] items-center justify-between gap-3 border-b border-[#dec2ff]/12 px-5 sm:px-10">
        {logoFailed ? (
          <span className="font-display text-lg font-extrabold tracking-tight">SYNKRATO</span>
        ) : (
          <img
            className="w-[128px] sm:w-[145px]"
            src={`${import.meta.env.BASE_URL}synkrato.svg`}
            alt="Synkrato"
            onError={() => setLogoFailed(true)}
          />
        )}
        <div className="flex items-center gap-2 sm:gap-4">
          {started && (
            <button
              type="button"
              onClick={resetChat}
              disabled={working}
              className="flex min-h-11 items-center gap-1.5 rounded-lg px-2 text-sm text-mist hover:bg-white/10 disabled:opacity-40"
            >
              <Icon name="plus" /> New chat
            </button>
          )}
          <span
            title={connectionTitle}
            className="inline-flex items-center gap-2 rounded-full border border-[#d5b6f8]/22 bg-[#d5b6f8]/8 px-3 py-1.5 text-xs font-medium text-mist"
          >
            <span className={`size-1.5 rounded-full ${connectionDot} ${connection === 'connecting' ? 'animate-pulse' : ''}`} />
            {connectionLabel}
            <span className="sr-only">{connectionTitle}</span>
          </span>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-[820px] flex-1 flex-col px-5 sm:px-8">
        <div
          className={`flex flex-1 flex-col ${
            started ? 'justify-end pt-5 pb-2 sm:pt-7' : 'justify-center pt-8 pb-6 sm:pt-12 sm:pb-10'
          }`}
        >
          {!started ? (
            <section className="mb-8 text-center sm:mb-10" aria-labelledby="welcome">
              <h1
                ref={headline}
                id="welcome"
                className="font-display text-[clamp(1.5rem,5.5vw,2.625rem)] leading-[1.2] font-bold tracking-[-0.04em] text-balance"
              >
                {['Imagine', 'your', 'warehouse'].map((word, index) => (
                  <span key={word}>
                    {index > 0 && ' '}
                    <span data-nudge className={`inline-block ${index === 2 ? 'text-[#d8b2ff]' : ''}`}>
                      <span className="inline-block motion-safe:translate-x-[var(--nudge-x,0px)] motion-safe:translate-y-[var(--nudge-y,0px)] motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-out">
                        {word}
                      </span>
                    </span>
                  </span>
                ))}
              </h1>
              <p className="mx-auto mt-5 max-w-[560px] text-base leading-relaxed text-mist sm:text-[17px]">
                {heroSubtitle}
              </p>
            </section>
          ) : (
            <section
              aria-label="Conversation"
              className="thin-scroll mb-4 flex max-h-[min(60dvh,680px)] flex-col gap-5 overflow-y-auto overscroll-contain rounded-xl p-1 sm:gap-6"
            >
              {messages.map(message =>
                message.role === 'user' ? (
                  <div
                    key={message.id}
                    className="max-w-[88%] self-end rounded-2xl rounded-br-sm border border-white/12 bg-[#4c2d65] px-4 py-3 text-[15px] leading-relaxed wrap-anywhere whitespace-pre-wrap"
                  >
                    <span className="sr-only">You: </span>
                    {message.text}
                  </div>
                ) : (
                  <article
                    key={message.id}
                    className="flex gap-3 text-[15px] leading-relaxed text-mist"
                  >
                    <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-white/15 bg-[#4c2d65] text-[#e0bfff]">
                      <Icon name="box" />
                    </span>
                    <div className="min-w-0 flex-1 pt-1">
                      <h2 className="mb-1 font-semibold text-[#fbf7ff]">Synkrato</h2>
                      {message.loading ? (
                        <div className="flex items-start gap-2 text-mist/85">
                          <span className="inline-flex items-center gap-1 pt-2">
                            <span className="loading-dot size-1.5 rounded-full bg-[#e0bfff]" />
                            <span className="loading-dot size-1.5 rounded-full bg-[#e0bfff]" />
                            <span className="loading-dot size-1.5 rounded-full bg-[#e0bfff]" />
                          </span>
                          <p className="whitespace-pre-wrap wrap-anywhere">{message.text || 'Working…'}</p>
                        </div>
                      ) : (
                        <p className="whitespace-pre-wrap wrap-anywhere">{message.text}</p>
                      )}
                      {message.payload?.kind === 'layout' && (
                        <LayoutCard report={message.payload.report} />
                      )}
                      {message.payload?.kind === 'result' && (
                        <ResultCard result={message.payload.result} />
                      )}
                    </div>
                  </article>
                ),
              )}
              <div ref={end} aria-hidden="true" />
            </section>
          )}

          {layout && (
            <div className="mb-2.5 flex flex-wrap items-center gap-1.5 text-[11px] text-mist/80">
              <span className="rounded-full border border-[#d5b6f8]/20 bg-[#4c2d65]/35 px-2.5 py-1">
                {layoutSource === 'imported' ? 'Imported layout' : 'Demo warehouse'} ·{' '}
                {layoutSummary(layout)}
              </span>
              <span className="rounded-full border border-[#d5b6f8]/20 bg-[#4c2d65]/35 px-2.5 py-1">
                {deltas.length > 0
                  ? `Scenario: ${deltas.map(d => describeDelta(d, layout)).join(', ')}`
                  : 'Baseline demand'}
              </span>
              {deltas.length > 0 && (
                <button
                  type="button"
                  onClick={clearScenario}
                  disabled={working}
                  className="rounded-full border border-white/10 px-2.5 py-1 text-mist/80 hover:bg-white/10 hover:text-[#fbf7ff] disabled:opacity-40"
                >
                  Clear scenario
                </button>
              )}
              <button
                type="button"
                onClick={() => void reloadDemo(false)}
                disabled={working}
                className="rounded-full border border-white/10 px-2.5 py-1 text-mist/80 hover:bg-white/10 hover:text-[#fbf7ff] disabled:opacity-40"
              >
                Reset demo
              </button>
            </div>
          )}

          <form
            onSubmit={submit}
            aria-label="Ask Synkrato"
            className="flex items-end gap-2.5 rounded-[22px] border border-[#e5ccff]/35 bg-linear-to-br from-[#e0bfff]/20 via-[#bd90e7]/10 to-[#562f79]/18 p-3 pl-3.5 shadow-[0_16px_45px_-24px_#12091e,inset_0_1px_0_#f4e1ff26] backdrop-blur-xl focus-within:border-[#d8b2ff] sm:gap-3 sm:p-3.5 sm:pl-4"
          >
            <input
              ref={fileInput}
              type="file"
              accept={IMPORT_ACCEPT}
              className="hidden"
              onChange={event => {
                const file = event.target.files?.[0]
                if (file) void handleImport(file)
              }}
            />
            <button
              type="button"
              onClick={() => fileInput.current?.click()}
              disabled={working}
              aria-label="Upload CSV or JSON warehouse layout export"
              title="Upload CSV or JSON warehouse layout export"
              className="grid size-11 shrink-0 place-items-center rounded-[13px] border border-white/10 bg-white/[0.04] text-mist transition-colors enabled:hover:bg-white/10 disabled:opacity-40"
            >
              <Icon name="file" className="size-[19px]" />
            </button>
            <textarea
              ref={input}
              value={draft}
              onChange={event => setDraft(event.target.value)}
              rows={started ? 1 : 2}
              maxLength={2000}
              disabled={busy !== null && !streaming}
              placeholder={
                started
                  ? 'Describe a demand shift, or say optimize…'
                  : 'Upload a CSV/JSON export or describe a demand shift…'
              }
              aria-label="Your warehouse question"
              onKeyDown={event => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  void send(draft)
                }
              }}
              className="min-h-11 w-full resize-none rounded-md bg-transparent py-2.5 text-base leading-6 text-[#fbf7ff] outline-none placeholder:text-[#cbb8dc] focus-visible:outline-none disabled:opacity-60"
            />
            <button
              type={streaming ? 'button' : 'submit'}
              onClick={streaming ? stop : undefined}
              disabled={!streaming && (busy !== null || !draft.trim())}
              aria-label={streaming ? 'Stop reply' : busy !== null ? 'Working' : 'Send question'}
              className="grid size-11 shrink-0 place-items-center rounded-[13px] bg-[#d9adff] text-[#281337] shadow-[0_2px_12px_#d9adff29] transition-colors enabled:hover:bg-[#edcfff] disabled:bg-[#b892e1] disabled:opacity-70"
            >
              {busy !== null ? (
                <span className="size-[18px] animate-spin rounded-full border-2 border-[#281337]/30 border-t-[#281337]" />
              ) : (
                <Icon name={streaming ? 'stop' : 'send'} className="size-[21px]" />
              )}
            </button>
          </form>

          <div className="mt-2 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-[11px] text-mist/55">
            <span>
              CSV columns: aisle (1-based), depth, sku, category (optional). JSON exports work too.
            </span>
            <button
              type="button"
              onClick={() => downloadTextFile('layout-template.csv', CSV_TEMPLATE, 'text/csv;charset=utf-8')}
              className="underline decoration-dotted underline-offset-2 transition-colors hover:text-[#fbf7ff]"
            >
              CSV template
            </button>
            <span className="text-mist/25">·</span>
            <button
              type="button"
              onClick={() =>
                downloadTextFile('layout-template.json', JSON_TEMPLATE, 'application/json;charset=utf-8')
              }
              className="underline decoration-dotted underline-offset-2 transition-colors hover:text-[#fbf7ff]"
            >
              JSON template
            </button>
          </div>

          {!started && connection === 'online' && layout && (
            <div className="mt-3 flex flex-wrap items-center justify-center gap-1.5 text-xs">
              <span className="text-mist/55">Try:</span>
              {QUICK_PROMPTS.map(prompt => (
                <button
                  key={prompt}
                  type="button"
                  onClick={() => void send(prompt)}
                  disabled={working}
                  className="rounded-full border border-[#d5b6f8]/20 bg-[#d5b6f8]/[0.07] px-3 py-1.5 text-mist transition-colors enabled:hover:border-[#d8b2ff] enabled:hover:bg-[#d5b6f8]/15 disabled:opacity-40"
                >
                  {prompt}
                </button>
              ))}
            </div>
          )}

          {dragging && (
            <p className="mt-3 text-center text-xs text-[#e0bfff]" role="status">
              Drop the CSV or JSON layout export to import it.
            </p>
          )}

          <p className="sr-only" role="status" aria-atomic="true">
            {announcement}
          </p>
        </div>
      </main>
    </div>
  )
}
