import { StatusClient } from './status.js';

export class HealthService {
  constructor() { this.client = new StatusClient(); }
  check() { return this.client.isReady(); }
}
