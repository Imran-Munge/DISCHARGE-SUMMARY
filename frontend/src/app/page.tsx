const workflow = [
  { number: "01", title: "Create encounter", detail: "Start with a patient and the current hospital visit.", status: "Foundation" },
  { number: "02", title: "Upload documents", detail: "Collect discharge notes, investigations, and relevant records.", status: "Planned" },
  { number: "03", title: "Review extracted facts", detail: "Check structured information against its original source.", status: "Planned" },
  { number: "04", title: "Doctor approval", detail: "An authorized doctor reviews and approves the final version.", status: "Planned" },
];

const metrics = [
  { label: "Active encounters", value: "—" },
  { label: "Documents processing", value: "—" },
  { label: "Awaiting doctor review", value: "—" },
];

export default function HomePage() {
  return (
    <main className="shell">
      <aside className="sidebar">
        <a className="brand" href="/">
          <span className="brand-mark">D</span>
          <span>discharge<span className="brand-light">.flow</span></span>
        </a>
        <div className="nav-label">WORKSPACE</div>
        <a className="nav-item active" href="/"> <span>◫</span> Overview</a>
        <a className="nav-item" href="/patients"><span>♙</span> Patients <small>Soon</small></a>
        <a className="nav-item" href="/admin"><span>⚙</span> Hospital setup <small>Later</small></a>
        <div className="sidebar-bottom">
          <div className="secure-note"><span className="secure-dot" /> Development environment</div>
          <p>Use synthetic records only. Real patient data is not enabled.</p>
        </div>
      </aside>

      <section className="main-panel">
        <header className="topbar">
          <div><span className="eyebrow">HOSPITAL WORKSPACE</span><h1>Overview</h1></div>
          <div className="user-chip"><span className="avatar">D</span><span><b>Demo workspace</b><small>Local development</small></span></div>
        </header>

        <section className="welcome">
          <div>
            <span className="pill"><span className="pill-dot" /> FOUNDATION PHASE</span>
            <h2>Clear records.<br /><em>Confident</em> handovers.</h2>
            <p>A structured workspace for preparing discharge summaries with source traceability and doctor-led approval.</p>
          </div>
          <div className="welcome-art" aria-hidden="true">
            <div className="art-ring ring-one" /><div className="art-ring ring-two" />
            <div className="document-card"><div className="doc-top"><span>DISCHARGE NOTE</span><span>•••</span></div><div className="doc-line wide" /><div className="doc-line" /><div className="doc-line short" /><div className="doc-divider" /><div className="doc-line wide" /><div className="doc-line" /><div className="doc-stamp">DRAFT</div></div>
          </div>
        </section>

        <section className="metrics">
          {metrics.map((metric) => <article className="metric-card" key={metric.label}><span>{metric.label}</span><strong>{metric.value}</strong><small>Available after backend setup</small></article>)}
        </section>

        <section className="section-heading"><div><span className="eyebrow">THE WORKFLOW</span><h2>From records to reviewed summary</h2></div><span className="muted">Milestone 1 of 8</span></section>
        <section className="workflow-grid">
          {workflow.map((item) => <article className="workflow-card" key={item.number}><div className="workflow-top"><span>{item.number}</span><span className="status">{item.status}</span></div><h3>{item.title}</h3><p>{item.detail}</p><div className="card-arrow">↗</div></article>)}
        </section>
        <footer className="footer"><span>DISCHARGE.FLOW · ENGINEERING PREVIEW</span><span>Clinical decisions remain with authorized clinicians.</span></footer>
      </section>
    </main>
  );
}
