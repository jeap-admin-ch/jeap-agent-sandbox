import java.sql.DriverManager;
import java.time.Duration;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.utility.DockerImageName;

/** Normal PostgreSQLContainer path: dynamic port, JDBC and default container mounts. */
public class JdbcPostgresProbe {
    public static void main(String[] args) throws Exception {
        try (var postgres = new PostgreSQLContainer<>(DockerImageName.parse("postgres:17-alpine"))
                .withImagePullPolicy(image -> false)
                .withStartupTimeout(Duration.ofSeconds(60))) {
            postgres.start();
            if (!postgres.getHost().equals("127.0.0.1") || postgres.getMappedPort(5432) <= 0) {
                throw new AssertionError("Expected a published sandbox-loopback port");
            }
            try (var connection = DriverManager.getConnection(
                    postgres.getJdbcUrl(), postgres.getUsername(), postgres.getPassword());
                 var statement = connection.createStatement();
                 var result = statement.executeQuery("SELECT 42")) {
                if (!result.next() || result.getInt(1) != 42) throw new AssertionError("SQL result");
            }
            var view = postgres.execInContainer("sh", "-ec",
                "test $(cat /proc/1/comm) = postgres; "
                + "test ! -e /proc/1/root/probe; test ! -S /var/run/docker.sock; "
                + "test ! -S /run/podman/podman.sock; echo POSTGRES_PID_VIEW_OK");
            if (view.getExitCode() != 0) throw new AssertionError(view.toString());
            System.out.println("TESTCONTAINERS_JDBC_SELECT_42_OK port=" + postgres.getMappedPort(5432));
            System.out.print(view.getStdout());
        }
    }
}
