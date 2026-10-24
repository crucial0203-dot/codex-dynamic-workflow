// Initial canvas framing is a one-time presentation step. Subsequent layout
// results update node coordinates while React Flow keeps the user's viewport.
export function shouldFitInitialViewport(hasCompletedInitialFit) {
  return hasCompletedInitialFit !== true;
}
