package sandbox;

import java.sql.DriverManager;
import java.time.Duration;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.utility.DockerImageName;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class NestedPostgresTest {
    @Test
    void postgresRunsThroughThePrivateApiAndPublishedPort() throws Exception {
        String image = System.getProperty("testcontainers.postgres.image", "docker.io/library/postgres:17-alpine");
        try (var postgres = new PostgreSQLContainer<>(
                DockerImageName.parse(image).asCompatibleSubstituteFor("postgres"))
                .withStartupTimeout(Duration.ofMinutes(2))) {
            postgres.start();
            assertEquals("127.0.0.1", postgres.getHost());
            assertTrue(postgres.getMappedPort(5432) > 0);
            try (var connection = DriverManager.getConnection(
                    postgres.getJdbcUrl(), postgres.getUsername(), postgres.getPassword());
                 var statement = connection.createStatement();
                 var result = statement.executeQuery("SELECT 42")) {
                assertTrue(result.next());
                assertEquals(42, result.getInt(1));
            }
            assertEquals(0, postgres.execInContainer("sh", "-ec",
                    "test ! -S /var/run/docker.sock; test ! -S /run/podman/podman.sock").getExitCode());
        }
    }
}
