# The image holds one static program and nothing else. The context is an unpacked release archive:
#     docker build -f deploy/Dockerfile -t bloodstream bloodstream-0.1.0-x86_64-unknown-linux-musl
FROM scratch
COPY bloodstream /bloodstream
COPY LICENSE-MIT LICENSE-APACHE third-party /licenses/
# An empty directory that belongs to the user below, for volumes that start empty.
COPY --chown=65532:65532 empty /data
USER 65532:65532
VOLUME /data
EXPOSE 7433 7434
ENTRYPOINT ["/bloodstream"]
CMD ["serve", "--dir", "/data", "--listen", "0.0.0.0:7433", "--metrics", "0.0.0.0:7434"]
