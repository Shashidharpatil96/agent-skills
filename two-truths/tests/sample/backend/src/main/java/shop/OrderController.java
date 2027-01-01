package shop;

import jakarta.validation.Valid;
import java.util.List;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/orders")
public class OrderController {

    private final OrderService orders;

    public OrderController(OrderService orders) {
        this.orders = orders;
    }

    @GetMapping
    public Page<OrderDto> list(Pageable page) {
        return orders.list(page);
    }

    @GetMapping("/{id}")
    public ResponseEntity<OrderDto> get(@PathVariable long id) {
        return ResponseEntity.of(orders.find(id));
    }

    @PostMapping
    public OrderDto create(@Valid @RequestBody CreateOrderRequest request) {
        return orders.create(request);
    }

    @PatchMapping("/{id}/note")
    public OrderDto updateNote(@PathVariable long id, @RequestBody NoteRequest request) {
        return orders.updateNote(id, request.text());
    }
}
