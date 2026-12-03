
import os
import socket
import threading
import logging

from protocol import recv_message, send_message
from handlers import handle_command


HOST = "0.0.0.0"
PORT = int(os.getenv("LISTEN_PORT", "2525"))
CLIENT_TIMEOUT = 60


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)


def handle_client(conn, address):
    logging.info("Client connected: %s", address)

    conn.settimeout(CLIENT_TIMEOUT)

    state = {
        "user": None,
        "peer_domain": None
    }

    try:
        while True:
            try:
                message = recv_message(conn)

            except socket.timeout:
                logging.warning("Client timed out: %s", address)
                break

            except (ConnectionError, ValueError):
                logging.warning("Invalid or closed connection: %s", address)

                try:
                    send_message(conn, {
                        "type": "ERROR",
                        "code": 400,
                        "message": "Invalid request"
                    })
                except OSError:
                    pass

                break

            logging.info(
                "Received command from %s: %s",
                address,
                message.get("type")
            )

            try:
                result = handle_command(conn, state, message)

                if result is False:
                    break

            except (ConnectionError, OSError):
                logging.warning("Connection lost: %s", address)
                break

            except Exception:
                logging.exception("Command processing failed")

                try:
                    send_message(conn, {
                        "type": message.get("type", "ERROR"),
                        "code": 451,
                        "message": "Temporary server error"
                    })
                except OSError:
                    break

    finally:
        conn.close()
        logging.info("Client disconnected: %s", address)


def start_server():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    try:
        server.bind((HOST, PORT))
        server.listen()

        logging.info(
            "MiniMail server listening on %s:%s",
            HOST,
            PORT
        )

        while True:
            conn, address = server.accept()

            client_thread = threading.Thread(
                target=handle_client,
                args=(conn, address),
                daemon=True
            )

            client_thread.start()

    except KeyboardInterrupt:
        logging.info("Server is shutting down")

    finally:
        server.close()


if __name__ == "__main__":
    start_server()
