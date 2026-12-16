export type Attachment = {
  id: string
  skipped: number
  items: { path: string; size: number; kind: string; images: string[]; preview?: string; notice?: string }[]
}
