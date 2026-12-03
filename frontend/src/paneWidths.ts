interface PaneWidthRequest {
  viewport: number
  sidebarVisible: boolean
  reviewVisible: boolean
  sidebarWidth?: number
  reviewWidth?: number
}

const SIDEBAR_DEFAULT = 220
const SIDEBAR_MIN = 160
const SIDEBAR_MAX = 520
const REVIEW_MIN = 330
const REVIEW_MAX = 960
const CHAT_MIN = 350

function constrainWidth(requested: number | undefined, defaultSize: number, minimum: number, maximum: number) {
  const max = Math.max(0, maximum)
  const min = Math.min(minimum, max)
  const fit = (size: number) => Math.min(max, Math.max(min, size))
  const defaultWidth = fit(defaultSize)
  const width = requested === undefined || !Number.isFinite(requested) ? defaultWidth : fit(requested)
  return { width, min, max, defaultWidth }
}

export function resolvePaneWidths(input: PaneWidthRequest) {
  const viewport = Number.isFinite(input.viewport) ? Math.max(0, input.viewport) : 0
  const narrow = viewport <= 760
  const sidebarDocked = input.sidebarVisible && !narrow
  // The fixed breakpoint keeps crossing a drag boundary from replacing a docked pane with an overlay.
  const overlay = viewport - (sidebarDocked ? SIDEBAR_DEFAULT : 0) < 840
  const reviewDocked = input.reviewVisible && !overlay
  const overlayMax = Math.floor(viewport * 0.88)
  const dockSpace = Math.max(0, viewport - CHAT_MIN)

  const sidebarWidth = (maximum: number) => constrainWidth(
    input.sidebarWidth, SIDEBAR_DEFAULT, SIDEBAR_MIN, Math.min(SIDEBAR_MAX, maximum),
  )

  // During viewport changes, keep the sidebar preference first, while reserving the review minimum.
  const initialSidebar = sidebarWidth(narrow ? overlayMax : dockSpace - (reviewDocked ? REVIEW_MIN : 0))
  const review = constrainWidth(
    input.reviewWidth,
    overlay ? 520 : Math.min(700, Math.max(390, viewport * 0.44)),
    REVIEW_MIN,
    overlay ? overlayMax : Math.min(REVIEW_MAX, dockSpace - (sidebarDocked ? initialSidebar.width : 0)),
  )
  const sidebar = sidebarWidth(narrow ? overlayMax : dockSpace - (reviewDocked ? review.width : 0))
  return { narrow, overlay, sidebar, review }
}
