package shop;

import java.util.Optional;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;

public interface OrderService {
    Page<OrderDto> list(Pageable page);

    Optional<OrderDto> find(long id);

    OrderDto create(CreateOrderRequest request);

    OrderDto updateNote(long id, String text);
}
