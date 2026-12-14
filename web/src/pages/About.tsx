import { site } from '../site'

export default function About() {
  return (
    <>
      <div className="page-head"><div><h1>About</h1></div></div>
      <section className="card" style={{ maxWidth: '62ch' }}>
        <p style={{ marginTop: 0 }}>
          Built by <a href={site.authorUrl} target="_blank" rel="noopener noreferrer">{site.author}</a>, a homebuyer who started this to research buying a property.
        </p>
        <p style={{ marginBottom: 6 }}>I also build small tools for local businesses:</p>
        <ul style={{ margin: '0 0 14px', paddingLeft: 20 }}>
          <li>The spreadsheet you retype every week</li>
          <li>The forms you copy by hand</li>
          <li>The report nobody has time to make</li>
        </ul>
        <p style={{ marginBottom: 0 }}>
          Tell me the task you'd most like to stop doing: <a href={`mailto:${site.email}`}>{site.email}</a>
        </p>
      </section>
      <section className="card" style={{ maxWidth: '62ch', marginTop: 14 }}>
        <h3 style={{ marginTop: 0 }}>Good to know</h3>
        <ul style={{ margin: '0 0 10px', paddingLeft: 20, lineHeight: 1.55 }}>
          <li>Price estimates are a guide: half land within about a fifth of the sale price, and they miss more on very cheap or damaged homes.</li>
          <li>Ranks and grades describe an area today. They don't predict prices.</li>
          <li>Hollow grade = rough grade: few sales, or a small area with few incidents.</li>
          <li>Asking rents, listing counts, and buyer competition are measured by ZIP code and mapped onto areas.</li>
          <li>Incident figures count police-recorded incidents.</li>
          <li>Listings are a sample of homes for sale. Photo notes come from an AI model and can miss things.</li>
        </ul>
        <p style={{ margin: 0 }}><a href="#/methods">How it's all worked out: Methods</a></p>
      </section>
    </>
  )
}
