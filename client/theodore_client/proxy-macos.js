/* A single URL Loading System exchange. The input file and both outputs live in a private directory. */
ObjC.import('Cocoa');
ObjC.import('CoreFoundation');
ObjC.import('CFNetwork');

function readText(path) {
    return ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(path, $.NSUTF8StringEncoding, null));
}

function writeText(path, content, atomic = false) {
    $(content).writeToFileAtomicallyEncodingError(path, atomic, $.NSUTF8StringEncoding, null);
}

function systemSettings() {
    return $.CFNetworkCopySystemProxySettings();
}

function scopes(settings) {
    const options = ObjC.deepUnwrap(ObjC.castRefToObject(settings)) || {};
    return [options, ...Object.values(options.__SCOPED__ || {}), ...Object.values(options.__SUPPLEMENTAL__ || {})];
}

function proxyChoices(entries) {
    const routes = [];
    for (const entry of entries) {
        const type = entry.kCFProxyTypeKey;
        if (type === 'kCFProxyTypeNone') routes.push('DIRECT');
        else if (type.startsWith('kCFProxyTypeAutoConfiguration')) return ['MAC'];
        else if (/^kCFProxyType(HTTP|HTTPS|SOCKS)$/.test(type)) {
            let host = entry.kCFProxyHostNameKey;
            const port = Number(entry.kCFProxyPortNumberKey);
            if (!/^[a-zA-Z0-9._:-]+$/.test(host) || !Number.isInteger(port) || port < 1 || port > 65535) return [];
            if (host.includes(':')) host = '[' + host + ']';
            routes.push((type.endsWith('SOCKS') ? 'socks5h://' : 'http://') + host + ':' + port);
        }
    }
    return routes;
}

function route(url) {
    const settings = systemSettings();
    for (const scope of scopes(settings)) {
        if (scope.ProxyAutoConfigEnable || scope.ProxyAutoDiscoveryEnable) return 'MAC';
    }
    const entries = ObjC.deepUnwrap(ObjC.castRefToObject($.CFNetworkCopyProxiesForURL($.NSURL.URLWithString(url), settings)));
    return proxyChoices(entries).join('\n') || 'FAILED';
}

const directDictionary = {HTTPEnable: 0, HTTPSEnable: 0, SOCKSEnable: 0,
    ProxyAutoConfigEnable: 0, ProxyAutoDiscoveryEnable: 0};
let delegates = 0;

function dictionaryFor(endpoint) {
    if (endpoint === 'DIRECT') return directDictionary;
    // NSURL doesn't know the SOCKS URL's scheme. Parse the same host and port as an HTTP URI.
    const proxy = $.NSURL.URLWithString(endpoint.replace(/^socks5h:/, 'http:'));
    const host = ObjC.unwrap(proxy.host), port = Number(ObjC.unwrap(proxy.port));
    if (endpoint.startsWith('socks5h:')) return {...directDictionary, SOCKSEnable: 1, SOCKSProxy: host, SOCKSPort: port};
    return {...directDictionary, HTTPEnable: 1, HTTPProxy: host, HTTPPort: port,
        HTTPSEnable: 1, HTTPSProxy: host, HTTPSPort: port};
}

function explicitPAC(spec) {
    const settings = spec.proxyDictionary ? $(spec.proxyDictionary) : systemSettings();
    const configured = spec.proxyDictionary ? [spec.proxyDictionary] : scopes(settings);
    if (!configured.some(scope => scope.ProxyAutoConfigEnable)) return undefined;
    const target = $.NSURL.URLWithString(spec.url);
    const entries = ObjC.castRefToObject($.CFNetworkCopyProxiesForURL(target, settings));
    let selected;
    for (let i = 0; i < Number(entries.count); i++) {
        const entry = entries.objectAtIndex(i);
        if (ObjC.unwrap(entry.objectForKey('kCFProxyTypeKey')).startsWith('kCFProxyTypeAutoConfiguration')) {
            selected = entry;
            break;
        }
    }
    const global = configured[0];
    if (!selected && !global.ProxyAutoConfigEnable) return undefined;
    let script = selected && ObjC.unwrap(selected.objectForKey('kCFProxyAutoConfigurationJavaScriptKey'));
    script = script || global.ProxyAutoConfigJavaScript;
    if (!script) {
        const pac = selected && selected.objectForKey('kCFProxyAutoConfigurationURLKey');
        const address = pac && !pac.isNil() ? ObjC.unwrap(pac.absoluteString) : global.ProxyAutoConfigURLString;
        if (!address) return [];
        const location = $.NSURL.URLWithString(address);
        if (location.isNil() || !/^https?$/.test(ObjC.unwrap(location.scheme)) ||
            !location.user.isNil() || !location.password.isNil()) return [];
        const buffer = $.NSMutableData.alloc.init;
        const answer = transfer({url: ObjC.unwrap(location.absoluteString), method: 'GET', headers: {},
            body: null, timeout: Math.min(8, spec.timeout), limit: 1048576, errorLimit: 0,
            proxyDictionary: directDictionary}, data => buffer.appendData(data));
        if (answer.status !== 200 || answer.error || answer.overflow) return [];
        script = ObjC.unwrap($.NSString.alloc.initWithDataEncoding(buffer, $.NSUTF8StringEncoding));
        if (!script) return [];
    }
    return evaluatePAC(script, target);
}

function evaluatePAC(script, target) {
    const result = $.CFNetworkCopyProxiesForAutoConfigurationScript($(script), target, undefined);
    return result ? proxyChoices(ObjC.deepUnwrap(ObjC.castRefToObject(result)) || []) : [];
}

function addEndpoint(response, dictionary, url) {
    if (!response.proxy && dictionary) {
        const secure = url.startsWith('https:');
        response.proxy = secure ? dictionary.HTTPSProxy : dictionary.HTTPProxy;
        response.port = secure ? dictionary.HTTPSPort : dictionary.HTTPPort;
    }
}

function run(argv) {
    if (argv[0] === 'route') {
        writeText(argv[2], route(readText(argv[1])) + '\n');
        return;
    }
    const bootstrap = argv[0] === 'bootstrap';
    const [input, output, result] = bootstrap ? [argv[1], argv[3], argv[4]] : argv;
    let spec;
    if (bootstrap) {
        const upload = $.NSData.dataWithContentsOfFile(argv[2]);
        spec = {url: readText(input), method: argv[6], headers: {}, timeout: Number(argv[7]),
                limit: 2 ** 31, errorLimit: 65536, body: null};
        if (spec.method === 'POST') {
            spec.body = ObjC.unwrap(upload.base64EncodedStringWithOptions(0));
            spec.headers['Content-Type'] = 'application/json';
            spec.limit = 8 * 1024 * 1024;
        }
        if (argv[8]) {
            spec.proxyDictionary = dictionaryFor(argv[8].slice(1));
        }
    } else {
        spec = JSON.parse(readText(input));
    }
    const end = Date.now() + spec.timeout * 1000;
    let choices;
    try { choices = explicitPAC(spec); }
    catch (_) { choices = []; }
    const file = $.NSFileHandle.fileHandleForWritingAtPath(output);
    let response = {error: 308, resolution: true};
    for (const choice of choices === undefined ? [null] : choices) {
        if (choice === 'MAC' || Date.now() >= end) break;
        const dictionary = choice ? dictionaryFor(choice) : spec.proxyDictionary;
        file.truncateFileAtOffset(0);
        response = transfer({...spec, proxyDictionary: dictionary, timeout: (end - Date.now()) / 1000},
            data => file.writeData(data), !bootstrap && argv[3] ? head => {
                const snapshot = {...head};
                addEndpoint(snapshot, dictionary, spec.url);
                writeText(argv[3], JSON.stringify(snapshot), true);
            } : undefined);
        addEndpoint(response, dictionary, spec.url);
        if (response.status || ![-1003, -1004].includes(response.error)) break;
    }
    file.closeFile;
    if (bootstrap) {
        const {status, headers, error, overflow, proxy, port, cause, resolution} = response;
        if (headers && argv[5] !== '/dev/null') {
            writeText(argv[5], 'HTTP/1.1 ' + status + '\r\n' +
                Object.keys(headers).map(name => name + ': ' + headers[name]).join('\r\n') + '\r\n');
        }
        const address = proxy && proxy.includes(':') ? '[' + proxy + ']' : proxy;
        const server = proxy && /^[a-zA-Z0-9._:-]+$/.test(proxy) && Number.isInteger(port) ?
            'proxy ' + address + ':' + port : '';
        const rc = overflow ? 63 : !error ? 0 : error <= -1200 && error >= -1206 ? 60 : error === -1001 ? 28 : 56;
        const code = status || (cause === 'PROXY_AUTH' ? 407 : '000');
        const evidence = resolution ? 'resolution' : cause === 'WEB_FILTER' ? 'refused ' + server : server;
        writeText(result, code + ' ' + rc + ' ' + evidence + '\n');
    } else {
        writeText(result, JSON.stringify(response));
    }
}

function transfer(spec, receive, announce) {
    const config = $.NSURLSessionConfiguration.ephemeralSessionConfiguration;
    config.timeoutIntervalForResource = spec.timeout;
    config.timeoutIntervalForRequest = spec.timeout;
    config.HTTPShouldSetCookies = false;
    config.URLCredentialStorage = undefined;
    config.URLCache = undefined;
    if (spec.proxyDictionary) config.connectionProxyDictionary = $(spec.proxyDictionary);
    const req = $.NSMutableURLRequest.requestWithURL($.NSURL.URLWithString(spec.url));
    req.HTTPMethod = spec.method;
    for (const name of Object.keys(spec.headers)) req.setValueForHTTPHeaderField(spec.headers[name], name);
    if (spec.body !== null) req.HTTPBody = $.NSData.alloc.initWithBase64EncodedStringOptions(spec.body, 0);

    const response = {};
    let finished = false;
    let limit = spec.limit;
    let length = 0;

    function record(http) {
        if (response.status || http.isNil() || !http.isKindOfClass($.NSHTTPURLResponse)) return;
        response.status = Number(http.statusCode);
        response.headers = ObjC.deepUnwrap(http.allHeaderFields);
        if (response.status >= 300) limit = Math.min(limit, spec.errorLimit);
        if (announce) announce(response);
    }

    ObjC.registerSubclass({
        name: 'TheodoreURLDelegate' + (++delegates),
        protocols: ['NSURLSessionDataDelegate'],
        methods: {
            'URLSession:task:willPerformHTTPRedirection:newRequest:completionHandler:': {
                implementation: function (_session, task, http) {
                    // Cancel while the redirect is awaiting a delegate decision.
                    record(http);
                    task.cancel;
                    finished = true;
                }
            },
            'URLSession:dataTask:didReceiveData:': {
                implementation: function (_session, task, data) {
                    if (!response.status) record(task.response);
                    const count = Math.min(Number(data.length), limit + 1 - length);
                    if (count > 0) receive(data.subdataWithRange($.NSMakeRange(0, count)));
                    length += count;
                    if (length > limit) {
                        response.overflow = true;
                        task.cancel;
                    }
                }
            },
            'URLSession:task:didFinishCollectingMetrics:': {
                implementation: function (_session, _task, metrics) {
                    const transaction = metrics.transactionMetrics.lastObject;
                    if (!transaction.isNil() && transaction.isProxyConnection) {
                        response.proxy = ObjC.unwrap(transaction.remoteAddress);
                        response.port = Number(ObjC.unwrap(transaction.remotePort));
                    }
                }
            },
            'URLSession:task:didCompleteWithError:': {
                implementation: function (_session, task, error) {
                    if (finished) return;
                    if (!task.response.isNil() && !response.status) record(task.response);
                    if (!error.isNil()) {
                        response.error = Number(error.code);
                        let underlying = error;
                        for (let depth = 0; depth < 4 && !underlying.isNil(); depth++) {
                            if (ObjC.unwrap(underlying.domain) === 'kCFErrorDomainCFNetwork') {
                                const code = Number(underlying.code);
                                if (code === 307) response.cause = 'PROXY_AUTH';
                                if (code === 311) response.cause = 'WEB_FILTER';
                                if (code === 308 || code === 309) response.resolution = true;
                            }
                            underlying = underlying.userInfo.objectForKey($.NSUnderlyingErrorKey);
                        }
                    }
                    finished = true;
                }
            }
        }
    });
    const session = $.NSURLSession.sessionWithConfigurationDelegateDelegateQueue(
        config, $['TheodoreURLDelegate' + delegates].alloc.init, $.NSOperationQueue.mainQueue);
    const task = session.dataTaskWithRequest(req);
    task.resume;
    const end = Date.now() + spec.timeout * 1000;
    while (!finished && Date.now() < end) {
        $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.025));
        if (announce && !response.status) record(task.response);
    }
    session.invalidateAndCancel;
    if (!finished) response.error = -1001;
    return response;
}
