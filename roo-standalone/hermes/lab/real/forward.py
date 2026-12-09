"""TCP pass-through: backend.test:443 on the broker's network to the backend on the host. TLS is not terminated here."""
import asyncio, os

HOST, PORT = os.environ["TARGET"].rsplit(":", 1)


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def handle(reader, writer):
    try:
        up_reader, up_writer = await asyncio.open_connection(HOST, int(PORT))
    except OSError:
        writer.close()
        return
    await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", 443)
    async with server:
        await server.serve_forever()


asyncio.run(main())
