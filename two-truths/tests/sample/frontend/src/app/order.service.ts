import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';
import { NewOrder, Order, Page } from './order.model';

@Injectable({ providedIn: 'root' })
export class OrderService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = '/api/orders';

  list(page: number): Observable<Page<Order>> {
    return this.http.get<Page<Order>>(`${this.baseUrl}?page=${page}`);
  }

  get(id: number): Observable<Order> {
    return this.http.get<Order>(`${this.baseUrl}/${id}`);
  }

  create(order: NewOrder): Observable<Order> {
    return this.http.post<Order>(this.baseUrl, order);
  }

  updateNote(id: number, note: string): Observable<Order> {
    return this.http.patch<Order>(`${this.baseUrl}/${id}/note`, { note });
  }
}
