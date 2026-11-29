/// <reference types="vite/client" />

declare const __APP_VERSION__: string
declare const process: { env: Record<string, string | undefined> }

declare module 'node:stream' {
  export class Writable {}
  export class Readable {}
}
