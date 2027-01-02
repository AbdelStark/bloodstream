// The files that the agents read, and which reader gets which of them.
export const AREAS = {
  design: ['docs/design.md', 'README.md'],
  operations: ['docs/operations.md', 'docs/benchmarks.md', 'ROADMAP.md'],
  protocol: ['docs/protocol.md', 'clients/python/README.md', 'clients/typescript/README.md'],
}
export const FILES = Object.values(AREAS).flat()
