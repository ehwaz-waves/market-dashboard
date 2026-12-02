// Drop-in Angular service (Angular 16+) for the data this repo publishes on GitHub Pages.
// Requires provideHttpClient() in your app config.
//
//   providers: [provideHttpClient(), { provide: MARKET_DATA_BASE_URL, useValue: 'https://ehwaz-waves.github.io/market-dashboard/data' }]
import { Injectable, InjectionToken, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable, shareReplay } from 'rxjs';
import { IndicatorHistory, NotesIndex, RiskSnapshot, ScreenSnapshot } from './market-data.models';

export const MARKET_DATA_BASE_URL = new InjectionToken<string>('MARKET_DATA_BASE_URL', {
  providedIn: 'root',
  factory: () => 'https://ehwaz-waves.github.io/market-dashboard/data',
});

@Injectable({ providedIn: 'root' })
export class MarketDataService {
  private http = inject(HttpClient);
  private base = inject(MARKET_DATA_BASE_URL);

  /** Today's QQQ risk snapshot (composite, indicators, Krinsky, Burry posture). Fetched once, cached. */
  readonly risk$: Observable<RiskSnapshot> = this.cached<RiskSnapshot>('latest.json');
  /** One row per trading day for charting. */
  readonly riskHistory$: Observable<IndicatorHistory> = this.cached<IndicatorHistory>('history/indicators.json');
  /** Weekly unusual-activity screen of every US stock (published before each open). */
  readonly screen$: Observable<ScreenSnapshot> = this.cached<ScreenSnapshot>('screener/latest.json');
  readonly notes$: Observable<NotesIndex> = this.cached<NotesIndex>('notes/index.json');

  /** Markdown commentary for one day, e.g. note('2026-12-01'). */
  note(date: string): Observable<string> {
    return this.http.get(`${this.base}/notes/${date}.md`, { responseType: 'text' });
  }

  private cached<T>(path: string): Observable<T> {
    return this.http.get<T>(`${this.base}/${path}`).pipe(shareReplay({ bufferSize: 1, refCount: false }));
  }
}
