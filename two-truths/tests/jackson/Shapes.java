import com.fasterxml.jackson.annotation.*;
import com.fasterxml.jackson.databind.*;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.exc.PropertyBindingException;
import java.util.*;
import lombok.*;

/** Asks the real Jackson and Lombok which JSON names these classes write and read. */
public class Shapes {
    @Data public static class LombokFlags {
        private boolean isActive;
        private Boolean isBoxed;
        private boolean plain;
        private String aName;
        private String URL;
        private int xCount;
        private boolean issued;
    }

    @Data public static class LombokRenamed {
        @JsonProperty("isActive") private boolean isActive;
        @JsonProperty("full_name") private String fullName;
        @JsonIgnore private String secret;
        @JsonProperty(access = JsonProperty.Access.WRITE_ONLY) private String password;
        @JsonProperty(access = JsonProperty.Access.READ_ONLY) private String createdBy;
        @JsonAlias({"mail", "e_mail"}) private String email;
        @Getter(AccessLevel.NONE) private String noGetter;
        private transient String skipped;
        private static String shared = "x";
    }

    @Getter public static class GetterOnly {
        private String visible;
        private final String fixed = "f";
    }

    public static class Plain {
        private String name;
        private String hidden;
        public int open;
        String packagePrivate;
        public String getName() { return name; }
        public void setName(String n) { name = n; }
        public String getURL() { return "u"; }
        public boolean isReady() { return true; }
        public Boolean isBoxedReady() { return true; }
        public String isText() { return "t"; }
        public String getFullTitle() { return "t"; }
        protected String getGuarded() { return "g"; }
        public void setWriteOnly(String s) { }
        public static String getShared() { return "s"; }
        @JsonProperty("label") public String buildLabel() { return "l"; }
    }

    public record Flags(boolean isActive, @JsonProperty("order_id") long orderId, @JsonIgnore String secret, String URL) { }

    @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
    @Data public static class Snake {
        private String firstName;
        private String orderID;
        private int line2Count;
        private String URLName;
        @JsonProperty("keepThis") private String renamed;
    }

    @JsonNaming(PropertyNamingStrategies.KebabCaseStrategy.class)
    @Data public static class Kebab {
        private String firstName;
        private String orderID;
        private String someURLName;
    }

    @Getter public static class ReadOnlyFlag {
        @JsonProperty("isOn") private boolean isOn;
    }

    @JsonIgnoreProperties({"internal", "version"})
    @Data public static class Base {
        private long id;
        private String internal;
    }

    @EqualsAndHashCode(callSuper = true)
    @Data public static class Child extends Base {
        private String title;
        private int version;
    }

    @Data public static class Address {
        private String street;
        private String city;
    }

    @Data public static class Unwrapped {
        private String name;
        @JsonUnwrapped private Address address = new Address();
    }

    public static class ByConstructor {
        private final String code;
        @JsonCreator public ByConstructor(@JsonProperty("code") String code) { this.code = code; }
        public String getCode() { return code; }
    }

    public enum Level { LOW, @JsonProperty("top") HIGH }

    public enum Coded {
        ONE("one"), TWO("two");
        private final String code;
        Coded(String code) { this.code = code; }
        @JsonValue public String getCode() { return code; }
    }

    static final Map<String, Object> SAMPLES = new TreeMap<>();

    public static void main(String[] args) throws Exception {
        for (Object o : List.of(new LombokFlags(), new LombokRenamed(), new GetterOnly(), new Plain(),
                new Flags(true, 1, "s", "u"), new Snake(), new Kebab(), new ReadOnlyFlag(), new Child(), new Unwrapped(),
                new ByConstructor("c"))) {
            SAMPLES.put(o.getClass().getSimpleName(), o);
        }
        ObjectMapper mapper = new ObjectMapper().enable(DeserializationFeature.FAIL_ON_IGNORED_PROPERTIES);
        Map<String, Object> out = new TreeMap<>();
        for (Map.Entry<String, Object> e : SAMPLES.entrySet()) {
            Set<String> writes = new TreeSet<>();
            mapper.valueToTree(e.getValue()).fieldNames().forEachRemaining(writes::add);
            Set<String> reads = new TreeSet<>();
            for (String name : args) {
                try {
                    mapper.readValue("{\"" + name + "\":null}", e.getValue().getClass());
                    reads.add(name);
                } catch (PropertyBindingException unknown) {
                    // Not a name this class accepts.
                } catch (JsonMappingException other) {
                    reads.add(name + " (error)");
                }
            }
            out.put(e.getKey(), Map.of("writes", writes, "reads", reads));
        }
        out.put("Level", Map.of("values", mapper.convertValue(Level.values(), List.class)));
        out.put("Coded", Map.of("values", mapper.convertValue(Coded.values(), List.class)));
        System.out.println(mapper.writerWithDefaultPrettyPrinter().writeValueAsString(new TreeMap<>(out)));
    }
}
