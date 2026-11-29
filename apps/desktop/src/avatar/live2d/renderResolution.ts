export const LIVE2D_IDLE_RESOLUTION = 1.5;

export function live2dRenderResolution(fullResolution: number, idle: boolean): number {
  return idle ? Math.min(fullResolution, LIVE2D_IDLE_RESOLUTION) : fullResolution;
}
