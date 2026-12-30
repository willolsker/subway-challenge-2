export const interfaceSpring = { type: 'spring', stiffness: 330, damping: 34, mass: .85 } as const
export const reveal = { initial: { opacity: 0, y: 7 }, animate: { opacity: 1, y: 0 }, exit: { opacity: 0, y: 5 }, transition: interfaceSpring }
