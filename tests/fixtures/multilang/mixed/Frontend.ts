export interface HealthView { render(status: boolean): void }
export class Frontend implements HealthView { render(status: boolean): void { console.log(status); } }
