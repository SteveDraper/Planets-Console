/** True when the event target is inside the open menu (or the menu itself). */
export function isEventInsideHomeworldMenu(
  target: EventTarget | null,
  menuElement: HTMLElement | null
): boolean {
  if (menuElement == null || !(target instanceof Node)) return false
  return menuElement.contains(target)
}
