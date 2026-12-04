"""USB bridge for harness.exe (Wine): executes the vendor driver's USB transfers with
pyusb and logs every one to a JSONL trace.  Single client, 127.0.0.1:41410.

usage: python usbbridge.py <trace.jsonl>
"""
import json, socket, struct, sys, time
import usb.core, usb.util

VID, PID = 0x07B3, 0x182B
OP = {1: "ctrl_out", 2: "ctrl_in", 3: "bulk_in", 4: "bulk_out", 5: "intr_in", 6: "log", 8: "devdesc"}

dev = usb.core.find(idVendor=VID, idProduct=PID)
if dev is None:
    sys.exit("scanner not found")
if dev.is_kernel_driver_active(0):
    dev.detach_kernel_driver(0)
dev.set_configuration()
usb.util.claim_interface(dev, 0)

trace = open(sys.argv[1], "a", buffering=1)
binf = open(sys.argv[1].rsplit(".", 1)[0] + ".bulk.bin", "wb")   # full bulk-in payloads
t0 = time.time()


def rec(**kw):
    kw["t"] = round(time.time() - t0, 4)
    trace.write(json.dumps(kw) + "\n")


def recvall(c, n):
    b = bytearray()
    while len(b) < n:
        k = c.recv(n - len(b))
        if not k:
            raise ConnectionError
        b += k
    return bytes(b)


srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 41410))
srv.listen(1)
print("bridge listening on 127.0.0.1:41410", flush=True)
conn, _ = srv.accept()
conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
rec(ev="connect")
nbulk = 0
carry = bytearray()
try:
    while True:
        op, a, b, c, d, e, plen = struct.unpack("<7I", recvall(conn, 28))
        payload = recvall(conn, plen) if plen else b""
        st, out = 0, b""
        try:
            if op == 1:
                if c == 0x82 and carry:   # new AHB transfer header: stale surplus must not leak
                    rec(op="carry_drop", n=len(carry))
                    carry.clear()
                st = dev.ctrl_transfer(a, b, c, d, payload, 5000)
                rec(op="ctrl_out", rt=a, req=b, val=c, idx=d, data=payload.hex())
            elif op == 2:
                out = bytes(dev.ctrl_transfer(a, b, c, d, e, 5000)); st = len(out)
                rec(op="ctrl_in", rt=a, req=b, val=c, idx=d, len=e, data=out.hex())
            elif op == 3:
                # The scanner streams whole 512-byte packets; usbscan.sys tolerates reads that
                # are not a packet multiple, libusb reports overflow and drops data.  Read whole
                # packets and carry the surplus over to the next read so the stream stays exact.
                while len(carry) < e:
                    want = e - len(carry)
                    want = (want + 511) // 512 * 512
                    chunk = bytes(dev.read(0x81, want, a))
                    carry += chunk
                    if len(chunk) < want:      # short packet = end of this transfer
                        break
                out = bytes(carry[:e]); del carry[:e]
                st = len(out)
                binf.write(out)
                rec(op="bulk_in", req_len=e, got=st, head=out[:32].hex(), total=nbulk, carry=len(carry), off=nbulk)
                nbulk += st
            elif op == 4:
                st = dev.write(0x02, payload, a)
                rec(op="bulk_out", len=len(payload), data=payload.hex())
            elif op == 5:
                try:
                    out = bytes(dev.read(0x83, max(e, 64), a))[:e]; st = len(out)
                    rec(op="intr_in", data=out.hex())
                except usb.core.USBTimeoutError:
                    st = 0
                except usb.core.USBError as ex:   # never let the event poll kill the session
                    rec(op="intr_in", err=str(ex)); st = 0
            elif op == 6:
                msg = payload.decode("latin-1")
                rec(op="log", msg=msg)
                print("harness:", msg, flush=True)
            elif op == 8:
                out = struct.pack("<4H", dev.idVendor, dev.idProduct, dev.bcdDevice, 0); st = 8
                rec(op="devdesc", data=out.hex())
        except usb.core.USBError as ex:
            st = -1
            rec(op=OP.get(op, op), err=str(ex), rt=a, req=b, val=c, idx=d, len=e, data=payload.hex())
            print("USB error", OP.get(op, op), ex, flush=True)
        conn.sendall(struct.pack("<iI", st, len(out)) + out)
except ConnectionError:
    rec(ev="disconnect")
    print("harness disconnected", flush=True)
finally:
    usb.util.release_interface(dev, 0)
    usb.util.dispose_resources(dev)
