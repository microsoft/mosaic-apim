/** Under the name of a row whose figures may be missing calls. */
export const CAN_LOSE_CALLS = 'At least: a self-hosted gateway can lose calls'

/** A figure that may be missing calls is a minimum: "At least 1,200". */
export function atLeast(text: string, applies: boolean | null | undefined) {
  return applies ? `At least ${text}` : text
}
