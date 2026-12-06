// Theodore's style questions, drawn (lane onboarding, 6 Dec 2026). When the assistant asks one of the three style
// questions Theodore's `style` answer gives it (AskUserQuestion with metadata source "theodore-style-<key>"), this draws
// the same slide two ways above the question, the two options side by side. Every other question is left exactly as it
// is. It reads only the pictures this plugin ships (assets/style: text files, as the plugin holds no binary file) and
// sends nothing anywhere.
import type { Register } from 'claude-code'

const SOURCE = 'theodore-style-'
// the question's key: the picture and the words a surface without pictures draws in its place
const PAIRS: Record<string, string> = {
  corners: '1  Soft corners    2  Sharp corners',
  fills: '1  Gentle gradients    2  Flat colour',
  pictures: '1  Photos with an overlay    2  No photos',
}
const WIDE = 980 / 306            // the pictures' shape: two slides side by side under their names

export const register: Register = on => {
  on('ui.render', { component: 'AskUserQuestion' }, async ($, e, next) => {
    const source = e.props.metadataSource
    const key = typeof source === 'string' && source.startsWith(SOURCE) ? source.slice(SOURCE.length) : ''
    const alt = PAIRS[key]
    const engine = await next(e)
    if (!alt) return engine
    try {
      const ui = $.ui.resolve(e) as Record<string, any>
      const { Box } = ui
      const root = $.plugin.root
      let picture
      if (e.surface === 'terminal' && ui.Image) {
        // the terminal: pixels in kitty, Ghostty and iTerm2, the two options' names elsewhere
        const base64 = String(await $.fs.read(`${root}/assets/style/${key}.png.b64`)).trim()
        const rows = 11
        picture = <ui.Image source={{ png: base64 }} columns={Math.round(rows * 2 * WIDE)} rows={rows} alt={alt} />
      } else if (ui.Svg) {
        // the Claude app, the editor and the phone: the picture inside an SVG, which each draws as an image
        const svg = String(await $.fs.read(`${root}/assets/style/${key}.svg`)).trim()
        if (svg.length > 131072) return engine
        picture = <ui.Svg source={svg} alt={alt} />
      } else {
        return engine
      }
      return (
        <Box flexDirection="column">
          {picture}
          {engine}
        </Box>
      )
    } catch {
      return engine           // a picture that cannot be drawn never stands in the question's way
    }
  })
}
