const groups: [string[], string][] = [
  [['1', '2', '3'], '#ee352e'], [['4', '5', '6'], '#00933c'], [['7'], '#b933ad'],
  [['A', 'C', 'E'], '#0039a6'], [['B', 'D', 'F', 'M'], '#ff6319'],
  [['G'], '#6cbe45'], [['J', 'Z'], '#996633'], [['L'], '#a7a9ac'],
  [['N', 'Q', 'R', 'W'], '#fccc0a'], [['S'], '#808183'], [['SI'], '#0039a6'],
]
export function routeColor(route: string) {
  return groups.find(([routes]) => routes.includes(route.replace(/X$/, '')))?.[1] ?? '#777d77'
}
export function routeInk(route: string) {
  return ['N','Q','R','W','L','G'].includes(route.replace(/X$/, '')) ? '#17201c' : '#fff'
}
