/* Original front-elevation illustrations for Eden's flat environment.
 * Trusted, fixed SVG fragments. The caller supplies the outer 144 × 116 SVG.
 */
const ink = '#204f42';
const ceramic = '#fffdf0';
const ceramicEdge = '#e3ead5';
const emerald = '#23876c';
const forest = '#123e34';
const mint = '#a8ddbd';
const sage = '#739c7c';
const gold = '#d5b260';
const glass = '#d5ead9';

const stroke = `stroke="${ink}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"`;
const fine = `stroke="${ink}" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"`;

function screw(x, y) {
  return `<circle cx="${x}" cy="${y}" r="1.35" fill="${gold}" stroke="${ink}" stroke-width=".65"/>`;
}
function indicator(x, y, color = mint, width = 4) {
  return `<rect x="${x}" y="${y}" width="${width}" height="2.5" rx="1.25" fill="${color}" stroke="none"/>`;
}
function leaf(x, y, scale = 1, mirrored = false) {
  return `<g transform="translate(${x} ${y}) scale(${mirrored ? -scale : scale} ${scale})" ${fine}>
    <path d="M0 19V5" fill="none"/>
    <path d="M0 10C-8 9-10 5-10 0C-3 0 0 3 0 10Z" fill="${emerald}"/>
    <path d="M0 6C1-1 6-4 11-4C11 2 7 6 0 6Z" fill="${mint}"/>
  </g>`;
}
function hardwareRow(x, y, width, accent = mint) {
  return `<rect x="${x}" y="${y}" width="${width}" height="8" rx="2.2" fill="${forest}" stroke="${ink}" stroke-width="1.2"/>
    ${indicator(x + 4, y + 2.8, accent, 3)}
    <path d="M${x + 12} ${y + 3}h${width - 25}M${x + 12} ${y + 5.3}h${width - 25}" stroke="${sage}" stroke-width=".85" stroke-linecap="round"/>
    <circle cx="${x + width - 5}" cy="${y + 4}" r="1" fill="${ceramicEdge}" stroke="none"/>`;
}

const art = {
  eden: `<g ${stroke}>
    <path d="M42 108v4h12v-4m36 0v4h12v-4" fill="${forest}"/>
    <rect x="32" y="12" width="80" height="93" rx="6" fill="${ceramic}"/>
    <path d="M37 18v81h70V18" fill="${ceramicEdge}" stroke-width="1.3"/>
    <rect x="40" y="22" width="64" height="39" rx="3" fill="${glass}"/>
    <path d="M44 25v31m56-31v31" stroke="${sage}" stroke-width="1.2"/>
    <path d="M47 25h8m34 0h8M47 57h8m34 0h8" stroke="${ceramic}" stroke-width="2.4"/>
    <g class="atlas-float">
      <path d="M72 26L86 40L72 56L58 40Z" fill="${emerald}"/>
      <path d="M72 26L72 40L58 40Z" fill="${mint}" stroke="none"/>
      <path d="M72 26L86 40H72Z" fill="#78c29b" stroke="none"/>
      <path d="M58 40H72V56Z" fill="#145f50" stroke="none"/>
      <path d="M72 26L86 40L72 56L58 40Z" fill="none"/>
      <path d="M65 40h14M72 33v15" stroke="#d7f0d7" stroke-width="1" opacity=".8"/>
    </g>
    <path d="M41 65h62" stroke="${sage}" stroke-width="1.1"/>
    ${hardwareRow(41, 69, 62)}
    ${hardwareRow(41, 79, 62, gold)}
    ${hardwareRow(41, 89, 62)}
    <rect x="28" y="5" width="88" height="11" rx="3.5" fill="${ceramic}"/>
    <path d="M43 9h6m4 0h6m4 0h6m4 0h6m4 0h6m4 0h6" stroke="${sage}" stroke-width="1.4"/>
    ${screw(34, 10.5)}${screw(110, 10.5)}
    <rect x="29" y="102" width="86" height="8" rx="3" fill="${ceramic}"/>
    <path d="M41 106h11m41 0h10" stroke="${sage}" stroke-width="1"/>
    <g class="atlas-flicker" stroke="none">${indicator(62, 105, mint)}${indicator(69, 105, gold)}${indicator(76, 105, mint)}</g>
    <path d="M27 81h-5v12h5m90-61h4v11h-4" fill="${ceramicEdge}" stroke-width="1.5"/>
    <path d="M23 85v4m96-54v4" stroke="${gold}" stroke-width="1.3"/>
    <path d="M121 95V73" fill="none" stroke-width="1.3"/>
    <path d="M121 82C114 80 114 75 115 71C121 72 123 76 121 82Z" fill="${emerald}" stroke-width="1.3"/>
    <path d="M121 77C122 70 127 67 132 68C131 74 128 77 121 77Z" fill="${mint}" stroke-width="1.3"/>
    <path d="M10 51h5m-2.5-2.5v5" stroke="${gold}" stroke-width="1.4"/>
  </g>`,

  worker: `<g ${stroke}>
    <path d="M19 97v13m108-13v13" fill="none" stroke-width="3.5"/>
    <path d="M22 98v10m102-10v10" stroke="${sage}" stroke-width="1.3"/>
    <rect x="40" y="11" width="94" height="64" rx="5" fill="${ceramic}"/>
    <rect x="46" y="17" width="82" height="50" rx="2" fill="${forest}" stroke-width="1.2"/>
    <path d="M52 22h7m3 0h3m-13 6h31" stroke="${sage}" stroke-width="1.2"/>
    <g class="atlas-flicker" stroke-width="1.6">
      <path d="M53 36l4 3-4 3m9 0h8" fill="none" stroke="${mint}"/>
      <path d="M62 36h20m-20 12h30m-25 5h16" stroke="#cae5b7"/>
      <path d="M86 36h15m-4 12h17m-27 5h15" stroke="${gold}"/>
      <path d="M62 59h10m4 0h20" stroke="${sage}"/>
    </g>
    <path d="M117 25h5m-5 5h5m-5 5h5" stroke="${sage}" stroke-width=".9"/>
    <path d="M80 76v7h14v-7" fill="${ceramicEdge}"/>
    <path d="M73 83h28" stroke-width="2.5"/>
    <circle cx="87" cy="71" r="1" fill="${gold}" stroke="none"/>
    <rect x="49" y="86" width="53" height="5" rx="1.5" fill="${ceramicEdge}" stroke-width="1.2"/>
    <path d="M54 88.5h2m3 0h2m3 0h2m3 0h2m3 0h13m3 0h2m3 0h2" stroke="${sage}" stroke-width="1"/>
    <path d="M119 84c4 0 6 2 6 6h-12c0-4 2-6 6-6Z" fill="${ceramic}" stroke-width="1.3"/>
    <path d="M119 85v2" stroke="${sage}" stroke-width="1"/>
    <rect x="7" y="92" width="130" height="7" rx="3" fill="${ceramic}"/>
    <path d="M15 95.5h8m105 0h2" stroke="${sage}" stroke-width="1"/>
    <path d="M14 66h20l-3 19H17Z" fill="${ceramic}"/>
    <path d="M16 70h16m-13 4v7" stroke="${sage}" stroke-width="1.1"/>
    <path d="M24 64V43" fill="none" stroke-width="1.4"/>
    <g class="atlas-float" stroke-width="1.4">
      <path d="M24 58C15 58 11 51 12 45C21 44 26 49 24 58Z" fill="${emerald}"/>
      <path d="M24 50C19 42 21 35 25 31C31 36 31 44 24 50Z" fill="${mint}"/>
      <path d="M25 59C25 51 31 47 37 47C37 54 33 59 25 59Z" fill="${sage}"/>
      <path d="M17 50l7 8m1-19v9m7 4-6 6" stroke="${ceramicEdge}" stroke-width=".85"/>
    </g>
    <path d="M15 22h5m-2.5-2.5v5" stroke="${gold}" stroke-width="1.4"/>
  </g>`,

  projects: `<g ${stroke}>
    <rect x="11" y="21" width="86" height="84" rx="6" fill="${ceramic}"/>
    <rect x="18" y="28" width="72" height="69" rx="3" fill="${emerald}"/>
    <path d="M24 34h59v57H24" fill="none" stroke="#8cc4a1" stroke-width="1"/>
    <path d="M17 45h6v10h-6m0 22h6v10h-6" fill="${gold}" stroke-width="1.25"/>
    <path d="M85 55v20" stroke="${forest}" stroke-width="2.6"/>
    <path d="M85 59v12" stroke="${mint}" stroke-width="1.1"/>
    <circle cx="56" cy="64" r="14" fill="${gold}"/>
    <circle cx="56" cy="64" r="9.5" fill="${ceramic}" stroke-width="1.3"/>
    <circle cx="56" cy="64" r="3" fill="${gold}" stroke-width="1.25"/>
    <path d="M56 52v3m0 18v3M44 64h3m18 0h3M48 56l2 2m12 12 2 2m0-16-2 2M50 70l-2 2" stroke-width="1.15"/>
    <path d="M56 60v-2m3 6h3" stroke="${ink}" stroke-width="1"/>
    ${screw(27, 38)}${screw(80, 38)}${screw(27, 87)}${screw(80, 87)}
    <rect x="7" y="104" width="94" height="7" rx="2.5" fill="${ceramicEdge}"/>
    <path d="M21 108h14m44 0h8" stroke="${sage}" stroke-width="1.1"/>
    <rect x="105" y="56" width="13" height="52" rx="2" fill="${ceramic}"/>
    <rect x="120" y="45" width="16" height="63" rx="2" fill="${emerald}"/>
    <path d="M109 61h5m-5 5h5m-5 33h5m11-48h6m-6 7h6m-6 42h6" stroke="${sage}" stroke-width="1.3"/>
    <path d="M124 66h8v13l-4-3-4 3Z" fill="${gold}" stroke-width="1.1"/>
    <path d="M104 108h32" stroke-width="2.3"/>
    <g ${fine}>
      <path d="M54 19v-8h18V5" fill="none"/>
      <circle cx="54" cy="15" r="2.4" fill="${mint}"/>
      <circle cx="72" cy="5" r="2.4" fill="${gold}"/>
      <path d="M72 11h10" fill="none"/>
      <circle cx="84" cy="11" r="2.4" fill="${mint}"/>
    </g>
    <path d="M24 14h12l-2 7h-8Z" fill="${ceramicEdge}" stroke-width="1.2"/>
    ${leaf(30, 6, 0.45)}
    <g class="atlas-flicker" stroke="none">${indicator(28, 93, gold, 3)}${indicator(34, 93, mint, 3)}</g>
  </g>`,

  evidence: `<g ${stroke}>
    <path d="M28 42v55c0 11 88 11 88 0V42" fill="${ceramic}"/>
    <path d="M29 79c1 12 85 12 86 0v18c0 11-86 11-86 0Z" fill="${ceramicEdge}" stroke="none"/>
    <path d="M28 60c0 14 88 14 88 0m-88 18c0 14 88 14 88 0m-88 19c0 11 88 11 88 0" fill="none"/>
    <ellipse cx="72" cy="42" rx="44" ry="10" fill="${ceramic}"/>
    <path d="M37 42c8 7 62 7 70 0" stroke="${sage}" stroke-width="1.1" fill="none"/>
    <path d="M34 48v8m0 12v7m0 13v7" stroke="${ceramicEdge}" stroke-width="2.5"/>
    <g class="atlas-flicker" stroke="none">
      ${indicator(40, 58, emerald, 4)}${indicator(47, 59, gold, 3)}
      ${indicator(40, 77, emerald, 4)}${indicator(47, 78, mint, 3)}
      ${indicator(40, 96, emerald, 4)}${indicator(47, 97, gold, 3)}
    </g>
    <path d="M98 57h5m-5 19h5m-5 19h5" stroke="${sage}" stroke-width="1.3"/>
    <path d="M55 111h34" stroke="${ink}" stroke-width="2.8"/>
    <g class="atlas-float">
      <circle cx="72" cy="26" r="22" fill="${ceramic}"/>
      <circle cx="72" cy="26" r="17.5" fill="${emerald}" stroke-width="1.3"/>
      <path d="M62 26l7 7 13-13" fill="none" stroke="${ceramic}" stroke-width="4"/>
      <path d="M59 13l-2-2m28 2 2-2" stroke="${gold}" stroke-width="1.2"/>
    </g>
    <path d="M18 84v17" stroke-width="1.3"/>
    <path d="M18 93C10 93 7 88 8 83C14 83 19 86 18 93Z" fill="${mint}" stroke-width="1.3"/>
    <path d="M18 87C19 80 23 77 28 78C28 84 24 88 18 87Z" fill="${emerald}" stroke-width="1.3"/>
    <path d="M125 57h6m-3-3v6" stroke="${gold}" stroke-width="1.4"/>
    <circle cx="128" cy="76" r="1.8" fill="${mint}" stroke="none"/>
  </g>`,

  fleet: `<g ${stroke}>
    <path d="M15 107v4h13v-4m90 0v4h13v-4" fill="${forest}"/>
    <rect x="8" y="29" width="38" height="79" rx="4.5" fill="${ceramic}"/>
    <rect x="98" y="24" width="38" height="84" rx="4.5" fill="${ceramic}"/>
    <rect x="53" y="12" width="38" height="96" rx="4.5" fill="${ceramic}"/>
    <path d="M16 36v4m5-4v4m5-4v4m5-4v4m5-4v4M106 31v4m5-4v4m5-4v4m5-4v4m5-4v4M61 19v4m5-4v4m5-4v4m5-4v4m5-4v4" stroke="${sage}" stroke-width="1.6"/>
    <rect x="13" y="46" width="28" height="55" rx="2" fill="${forest}" stroke-width="1.2"/>
    <rect x="103" y="41" width="28" height="60" rx="2" fill="${forest}" stroke-width="1.2"/>
    <rect x="58" y="29" width="28" height="72" rx="2" fill="${forest}" stroke-width="1.2"/>
    <g stroke="${sage}" stroke-width="1.25">
      <path d="M18 55h18m-18 12h18m-18 12h18m-18 12h18M108 50h18m-18 12h18m-18 12h18m-18 12h18m-18 9h18M63 38h18m-18 12h18m-18 12h18m-18 12h18"/>
    </g>
    <g class="atlas-flicker" stroke="none">
      ${indicator(17, 51, mint, 3)}${indicator(17, 63, gold, 3)}${indicator(17, 75, mint, 3)}${indicator(17, 87, mint, 3)}
      ${indicator(107, 46, mint, 3)}${indicator(107, 58, mint, 3)}${indicator(107, 70, gold, 3)}${indicator(107, 82, mint, 3)}
      ${indicator(62, 34, gold, 3)}${indicator(62, 46, mint, 3)}${indicator(62, 58, mint, 3)}${indicator(62, 70, gold, 3)}
    </g>
    <circle cx="72" cy="88" r="7.5" fill="${sage}" stroke="${mint}" stroke-width="1"/>
    <circle cx="72" cy="88" r="2" fill="${forest}" stroke="none"/>
    <path d="M72 82v3m0 6v3m-6-6h3m6 0h3m-10-4 2 2m4 4 2 2m0-8-2 2m-4 4-2 2" stroke="${forest}" stroke-width="1"/>
    <path d="M16 105h5m13 0h4m24 0h5m13 0h3m24 0h5m13 0h4" stroke="${sage}" stroke-width="1.1"/>
    ${screw(57, 16)}${screw(87, 16)}
    <path d="M113 17V9" stroke-width="1.2"/>
    <path d="M113 14C106 14 103 10 104 6C110 5 114 9 113 14Z" fill="${emerald}" stroke-width="1.2"/>
    <path d="M113 10C115 4 120 3 124 5C122 11 119 12 113 10Z" fill="${mint}" stroke-width="1.2"/>
    <path d="M30 14h5m-2.5-2.5v5" stroke="${gold}" stroke-width="1.3"/>
  </g>`,
};

/** Return an immutable illustration fragment without an outer SVG element. */
export function stationArt(id) {
  return Object.prototype.hasOwnProperty.call(art, id) ? art[id] : '';
}
