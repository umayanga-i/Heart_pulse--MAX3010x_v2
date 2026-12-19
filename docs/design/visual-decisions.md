# Pleth UI design review

Stitch project: https://stitch.withgoogle.com/projects/626906668089141854

Generated with fictional data only before frontend implementation. Reviewed desktop light HTML/screenshot, mobile drawer screenshot, desktop dark screenshot and empty/upload-state screenshot. Stitch also generated a dark mobile reference. Reviewed the implemented desktop light/dark and mobile screenshots after local browser checks.

- Desktop: a 290px white sidebar with search, teal upload action, dashed CSV dropzone, bordered recording items. Active item gets a pale teal fill and teal outline. Header and main workspace on a cool grey canvas.
- Main hierarchy: editable title and date/source, subject details, metadata chips, four metrics, one amber warning, stacked signal charts, separate Zoom card, analysis range and downloads.
- Palette: teal #0d9488 actions, slate text, muted cool surfaces; red beats and HR trend, green valid IBI, grey beat HR. Dark mode uses charcoal/slate surfaces with brighter teal and visible gridlines. Flat borders, modest radii, no decorative imagery.
- Mobile: single-column content, sidebar as left drawer with dimmed backdrop, explicit Close button, Escape and focus handling. Details and summary tiles wrap.
- Typography: local system sans; 16px body, 14px labels; no remote fonts, icon packages, Tailwind CDN or remote assets from generated HTML.
- Upload: real byte-transfer progress followed by indeterminate server analysis. Inline error includes retry guidance. Empty state offers CSV upload.
- Specification corrections to generated placeholders: only CSV accepted; idx/host_time optional; filter is 0.5–5 Hz, smoothing is 10 BEATS; no fabricated motion/SQI/ectopic claims, telemetry version, archive/calibration or settings pages. Warning text comes solely from the analyzer. Add subject name and beats used/rejected explicitly.
- Plotly replaces generated illustrative SVG charts. Full-resolution analysis remains Python; overview retains local waveform extrema and zoom fetches a bounded full-resolution segment.

Screen references: desktop light a401de0867244cdaa9ef6dd47073ab69; desktop dark 37c2c75de6f4418591ed7af7905fa3d0; mobile light 57905ecd6c034a20b18139ce65baf4c4. Additional screen IDs are available in the private Stitch project.
